# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Security
- Where the bot token is in the environment aipager starts with (an `EnvironmentFile=` line in the service, a `config.env` from an older install, variables in a macOS LaunchAgent, `docker run -e CLAUDE_TG_BOT_TOKEN`, or a shell that exports it), every Claude Code session got it too, and so did every command run in one: anyone with a shell in a session could read it with `env`. aipager now leaves every `CLAUDE_TG_*` setting out of the sessions and out of every program it starts, and the Claude and Anthropic credentials out of the programs that are not Claude Code (git, dtach, ps, systemctl, cloudflared, installers). Nothing else in the environment changes: proxies, `PATH` and the keys Claude needs stay. If people other than you had a shell in a session on such an install, make a new token with [@BotFather](https://t.me/BotFather) (`/revoke`) and enter it with `aipager config`. Sessions started before the update keep the old environment until they are restarted. This keeps the token from being handed out, not from being looked for: a command in a session runs as your user and can still read aipager's settings file and the daemon's own environment; only a separate system user for aipager keeps a member with a shell away from them.

### Fixed
- A session with many screenshots has a Claude Code transcript of a gigabyte or more (every screenshot is one line of several MB). At every permission question aipager read that whole transcript to find the pending tool, and the daemon grew to several times its size; a turn's card did the same from the transcript's start when aipager could not read its size at the turn's start. The system then killed the daemon: a tap on Allow sent meanwhile was lost, and Claude Code refused the command after its 2 minutes. Transcripts are now read in pieces (at most 32 MB at a time beside the bot's work, at most 1 MB where a tap would wait), the picture data of screenshots is left out without being read as text, and the daemon stays near 100 MB. Nothing to do: update and restart.
- With Opus 5.6 (Claude Code 2.1.355 and later), Claude Code files some of Claude's comments between tool calls as short "updates" of its thinking; the terminal shows them with "· summary" behind. The busy card showed only Claude's other comments and left these out. They are now on the card too, once each, above the tool calls they lead to, also in the Mini App's view of the turn, in a turn that waits for background agents, and after a restart of aipager during a turn. Claude's real thinking is still never shown: only a comment that Claude Code both asked for as an update and marked as one is shown, so with thinking text turned on (`showThinkingSummaries`), with an older model, or behind a gateway or another provider that sends real thinking back, nothing of the thinking reaches Telegram. The answer message is unchanged.
- With Claude Code 2.1.358, a comment of Claude's could land on the busy card below the tool call it introduced instead of above it: Claude Code's hook now names a message differently from its transcript, so aipager could no longer tie the two together. It now matches them by the comment's words.

## [1.10.13] - 2026-12-31

### Security
- Where people have roles in your chats: when the path of your home folder held a `[` or `]` (or a `*` or `?`), some of the files a member's turn may never read were not protected, such as `~/.netrc`, `~/.git-credentials` and Claude's login, and the same went for an instance folder (`AIPAGER_INSTANCE_DIR`) or the control socket's folder with such a name. They are protected now, whatever the folder is called.
- aipager now finds `git` (for the Mini App's diff) and `dtach` only in the folders of `PATH` that are full paths. A `.` or an empty entry in the daemon's `PATH` could have made it run a `git` or a `dtach` that lies in a session's project folder. Where no `dtach` is found that way (and the bundled one is missing), a session no longer starts: the chat says "dtach not installed". The same goes for the hook and status line commands aipager writes into Claude Code's settings, which are always full paths now (a `.` in `PATH` could have put a relative one there, run in every project), and for the `pgrep`, `systemctl` and `pkill` that `aipager config` and `aipager uninstall` start. Homebrew, pipx, snap and Nix installs keep exactly the commands they had.
- A tool call in a turn with the owner's rights skipped the full check only when the end of Claude Code's transcript showed no message from outside the session. A transcript that was there but could not be read counted as showing none; such a call now takes the full check.

### Fixed
- When the daemon's control socket file was removed while it ran (a clean-up of the runtime folder, or a stray test), no hook reached aipager any more: no answer arrived in the chat and every message said "Not taken by Claude Code", until a restart. aipager now notices within about 2 seconds, binds the socket again, and reads each session's transcript once, so an answer that was missed meanwhile still arrives, once, and a turn still running gets its card. A message sent while the socket was gone is no longer called not taken when Claude Code took it; when that cannot be told, the chat says that the connection was lost, not that the message was refused. When the socket cannot be made again (another aipager answers there, no permission), the log and the chat say so once and aipager keeps trying. The hook spill folder is made again when the runtime folder was emptied. aipager never takes a socket another daemon answers on, and removes only its own when it stops.
- A message sent right after a turn was halted by a blocked tool (or stopped) could be dropped with only a 🤷: it waited for the turn that was ending, and was dropped with the messages that had waited before. The session is now free again as soon as the turn is interrupted, so such a message runs as a turn of its own, with its sender's rights. Messages Claude had already queued for the halted turn are cleared from its input box, as after a Stop, so they never join the next person's message: they get a 🤷, send them again. Several refused calls of one turn halt it once, and a second tap on Stop never stops the turn that started after it; a second /stop says that the session is already stopped.
- When aipager stopped, it could send its stop signal to the number of a usage check that had already ended, which by then another process could have. And a recorded process number of 0 or below (which names a group of processes, aipager's own among them) or one too large for the system counted as a running process, or ended the check with an error. Neither happens now.
- A file of aipager's that a crash or another program left with damaged bytes (its record of the sessions, the chats' settings, the rate-limit state, the rules of a running turn) is now treated as a damaged file: aipager starts and works without it. A damaged record of the sessions is no longer written over at the next save either: it is kept as `aipager-sessions.json.damaged-<time>` beside the new one (the last three), and the log says so. Before, bytes that are no text ended the start of the daemon or `aipager status` with an error.

## [1.10.12] - 2026-12-30

### Security
- When other people can use the bot: a prompt that Claude scheduled in a member's turn kept that member's rights if the member was removed, or got a lower role, while aipager was not running or the session had ended. Such prompts are now held to what the person who asked for them may do now, at every start and every change of roles. A prompt whose rights cannot be saved (a full disk) is no longer scheduled.

### Fixed
- A recurring prompt that Claude scheduled (every morning, say) was refused every day after a restart of the computer, with only "Bash is in this role's deny_tools": Claude Code brings it back when the session is resumed, but aipager had kept its permissions in the temp folder, where a restart clears them. They now live in aipager's own folder in your home. For a scheduled prompt that lost its permissions already, the chat now says so: ask Claude there to delete it and schedule it again.
- After a restart of the computer or container, sessions whose Claude was gone could stay listed as idle. That happened where the temp folder outlives a restart (many containers) and after a session's process was killed the hard way. Messages to them went nowhere, with no more than "Failed to send", and `aipager resume` said "already running". aipager now asks whether anybody still answers behind a session's socket file: such a session counts as ended, a message to it is answered with a **Resume** button, and `aipager resume` and `aipager status` say the same. The leftover file is removed when its name is used again, never while a process holds it. `aipager session` follows the same rule now: it no longer takes a session that is only slow to answer for a dead one and starts a second Claude in its place.

## [1.10.11] - 2026-12-30

### Security
- On a computer with several user accounts, another account could put files where aipager keeps its session files in the shared temp folder, and aipager trusted them. That could change what a message was allowed to do, or show a message to that account. aipager now reads and writes only files of its own account there. Where people have roles in your chats, a message for a session with such a file in the way is not sent, and the chat names the file, so you can remove it or use another session name; the same goes for a file of yours that has been given a second name (a hard link). Without roles the message goes out and the log names the file. Sessions of another account's aipager no longer show up as yours, and uninstall removes only your own files. Not covered: on a system without `XDG_RUNTIME_DIR` (macOS, some containers) aipager's control socket itself is in the shared temp folder, where another account can take its place or send to it. On a computer only you use, nothing changes. Update if other people have an account on the same computer. See `docs/security.md`.
- While aipager wrote its configuration (with the bot token), the setup's draft, a session's description, the list of sessions (with the last prompts) or the chats' settings, the new copy could be read by other accounts of the computer for a moment, and after a full disk a half-written copy could stay behind like that. These files are now private from the start, a failed write leaves nothing behind, and what a killed write left is removed at a later write, once it is a minute old. If your disk was full once, look for `aipager.yaml.tmp` in `~/.config/aipager` and delete it.
- Every message aipager types into a session leaves a small file with its sender's rights. If that file was damaged or cut off (a full disk, a power cut) while a message of the owner was waiting beside it, the member's message ran with the owner's rights. An admin's slash command could run without the limits of its role, as if typed at the terminal, also with nothing beside it, and also when the file could not be written. Now a file that cannot be read counts as the strictest rules until the turn ends, or for a day at most, and a message whose file cannot be written is not sent: the chat says so. Other cut-off files count as not written. If you are the only person who uses your aipager, nothing changes. Update if other people can write to your sessions.
- In a session whose folder also holds aipager's control socket (`/tmp` on a system without `XDG_RUNTIME_DIR`, such as macOS or a container), a member's turn could write the small files aipager keeps beside that socket, or put a folder in the socket's place, which kept aipager from starting the next time. It could not gain rights that way. Those files and the socket can no longer be written by a restricted turn, and the ones that name other chats can no longer be read.

### Fixed
- A session started in a git repository did not come up when Claude Code had been told to trust a folder above it but not the repository itself. aipager now answers for the repository's own folder. For a subfolder or a linked worktree of a repository Claude Code does not trust yet, where a yes covers more than the folder you chose, the chat asks you first: tap **Yes, trust it**, then start the session again.

## [1.10.10] - 2026-12-29

### Security
- A message that was stopped before Claude had begun to answer could run with the next writer's rights. aipager now empties Claude Code's input box after a stop, in every install (only of such a message, never of something a person at the terminal is typing). And when other people can use the bot, a prompt that holds more than the messages aipager knows runs with the strictest rights of everyone whose text is in it, or the strictest rules when that cannot be told. The other way round, a draft that someone at the terminal had left in the box lifted the limits of a member's message typed after it; that message now keeps them. In an install only the owner uses, no message's rights change. And after a message whose sender aipager no longer knows, a turn Claude starts by itself (a goal's check-in, a finished background task) no longer has the rights of the turn before it.
- A member could learn something about files he may not read, aipager's own configuration included. When other people can use the bot, sessions now start with rules that keep Claude's edits out of aipager's own files and Claude Code's login. They hold for the owner's turns too: Claude can still read aipager's files, but no longer edit them, and Claude Code also refuses it `sed -i`, `>`, `tee`, `cp`, `mv` and `rm` there. Change aipager's settings with `aipager config` in a terminal, or open the file in your own editor. For every other file, aipager's hook now hears of an edit Claude Code answered by itself (with Claude Code 2.1.358 or newer) and counts one about a file the turn may not read as a refused read: the turn stops and the chat says why. Restart running sessions to apply it. See `docs/security.md` for what stays possible.
- A project's Claude Code settings (`env` in `.claude/settings.json` or `settings.local.json`) could keep aipager's safety check from running. When other people can use the bot, aipager now takes the values that matter for its check back, does not start a session in a project that sets a variable it cannot take back, and closes a running one when that happens; the message names the variable, so you can remove it and start again. In an install only the owner uses, every project starts as before. Update if other people can use your bot. See `docs/hooks.md`.

## [1.10.9] - 2026-12-29

### Security
- A background task's report that wakes the session, or a background agent's message to it, now runs with no more than the rights of the call that started that task. When it came less than 10 seconds after another person's turn ended, or while a job of the owner's was still waiting for a task of its own, it ran with the rights of that turn or job, so an admin's Monitor or background command could have Claude run a command with the owner's rights that the admin's own turn was refused. The owner's own work goes on as before: a stricter report holds only the turn it starts (a refusal in it does not halt the next report), and the next report of the owner's own task, the next `/goal` check-in and the owner's background agents keep the owner's rights. An agent started by another agent that stopped before its message was taken in is looked up through Claude Code's record of its start, else held to the strictest rules when the install has members. Inside a message's own turn that waited behind another person's turn, a stricter report still holds the rest of that job. A `/goal` check-in right after such a report now runs with the job's own rights, as it already did when it came more than 10 seconds later. A task whose start aipager did not record keeps the rights the session has at that moment, as before. Not covered: a task's output that Claude Code takes into a turn already running (with no new prompt) still runs with that turn's rights, so give background tools only to people you trust (see Known limits in docs/security.md).
- A plugin installed from a marketplace that is a folder or a `marketplace.json` file on this computer is now switched off at the start of a session other people can use when its folder there holds a mod. aipager looked only at the plugin's installed copy, but Claude Code reads such a plugin from the marketplace's folder (also for an older install that did not record where in it), so a mod put there after the install ran a command aipager had refused.

### Fixed
- Allow on a risky delete (a Bash `rm`) in Auto mode now really allows it. Claude Code does not take that answer from a hook in Auto: it asked again in its terminal, where nobody saw it, and blocked the command after 2 minutes, while aipager said "Allowed". aipager now answers that second question itself, with a plain one-time Yes, only after your tap and only when Claude Code's own record shows that the question came with it. "Allowed" is said only once the command ran or the question went away after that; otherwise the chat says what happened and the buttons stay. While another prompt may be on screen, Allow on such a delete in Auto presses nothing and says so; Deny still works.
- The line that says when Claude Code refuses a risky delete by itself is back on prompts in Auto mode. Newer Claude Code versions leave out a field there that aipager looked for.

## [1.10.8] - 2026-12-29

### Security
- When other people can use the bot, aipager now switches Claude Code mods (plugins with a hooks module) off when it starts a session. A mod answers after aipager's safety check, so one that says "allow" ran a command aipager had refused to an admin, or a tool a member's role does not have. That includes a mod that merely lies in the project's `.claude/skills` folder. Ordinary plugins stay on, and owner-only installs keep their mods. Restart running sessions to apply it, and restart a session after adding a plugin. `docs/hooks.md` lists the few ways to load a mod that this does not cover.
- An agent that another agent starts now has the rights of the agent that started it. Before, it got the rights of the turn running at that moment, which could be the owner's typed in the terminal, so a member's agent could start one that ran commands. A message sent into a running agent now counts too, from the conversation or from another agent, to its id or its name: from then on the agent's calls, the tasks it starts and its report have no more than the sender had. When other people can use the bot, an agent whose rights aipager cannot save (a full disk, a folder it cannot write) is not started, and Claude is told why; the same goes for such a message and for a command of a turn without the owner's rights. And an agent whose rights aipager does not know gets the strictest rules: only its own calls are refused, never the whole turn, and Claude is told to start it again. An install the owner alone uses refuses none of this. See `docs/security.md`.

### Fixed
- A session started in the moment another one ended could be gone after a few seconds, with the first message lost. The Claude Code that was closing wrote its old copy of `~/.claude.json` over the trust aipager had just noted for the new session's folder, so Claude Code asked "Trust this folder?", and the message answered it with no. aipager now checks that the folder is still marked as trusted right before it starts Claude Code.
- The end of a command that one of the session's background agents had started could stop the owner's running turn with "Bash command blocked by safety policy". aipager had not kept whose rights that command had, so it held the whole turn to the strictest rules. aipager now keeps them for the commands, monitors and agents such an agent starts: those of the call itself, never more than the call that started the agent had. Anything whose start aipager did not see still counts for the strictest rules.
- What an agent started by another agent, or an agent running in the foreground, runs in the background no longer counts as nobody's: it keeps that agent's rights. And when a message that waited behind a turn runs as a turn of its own, the end of a task whose record aipager lost no longer holds that turn to the rights of the turns before it, when Claude's transcript shows the turn started the task itself. Both could stop the owner's own work with "Bash is in this role's deny_tools".

## [1.10.7] - 2026-12-27

### Security
- A command that an admin's rules refuse through `Bash` is now refused through Claude's `Monitor` and `PowerShell` tools too. They were not checked, so an admin could have Claude print the bot token with `Monitor`. The same goes for a custom role's `deny_bash_patterns`. Members with the built-in `user` and `read_only` roles never had these tools.
- When an install has members and aipager's hook cannot run (it is missing, crashes or takes too long), Claude Code now refuses the tool call or the message instead of going on. Before, the tool call ran unchecked, and a member's message could run with the rights of the person who wrote before them. This needs Claude Code 2.1.295 or newer and applies to sessions started from now on. Owner-only installs and Claude sessions aipager did not start are not affected.

### Fixed
- A turn is halted only when aipager really refused one of its tool calls. Text that merely quoted aipager's words, such as a log or a page about aipager that Claude printed, could halt a turn with "a prior tool call this turn was blocked by safety policy", and then every wake-up after it until a new message.
- A second Claude started inside a session (`claude -p` in a script, or `aipager doctor`, which checks the sign-in that way) is no longer taken for the session itself. Its prompt put the strictest rules in place of the running turn's, so the session's own background agents were stopped with "Blocked by safety policy: Bash is in this role's deny_tools" and the turn was interrupted, and its end showed "Session exited". It is now left out of the session's card, rights and status. Its tool calls are held to what the session's running turn may do, its permission questions no longer appear in Telegram (`claude -p` refuses such a call by itself), and it cannot send files to the chat. Off Linux this is recognised for `claude -p` and the Agent SDK, not for an interactive Claude started inside a session.
- When aipager moved to another folder (another virtual environment, or from pipx to uv), Claude Code's settings kept naming its old, missing hook, and `aipager doctor` said all was well. aipager now points them at its new place when it starts and before a session starts, and the doctor reports a hook that does not exist.

## [1.10.6] - 2026-12-26

### Fixed
- aipager now asks for a version of its Telegram library that works with it: python-telegram-bot 22.7 or later, but not 23. With an older one its buttons failed, and an upgrade could keep an older one. Version 23 removes things, and a new install would have taken it on the day it came out.
- A background command that never finished because its Claude session ended is now shown as stopped once Claude Code reports it. It stayed counted as running before.

## [1.10.5] - 2026-12-26

### Changed
- `systemctl --user restart aipager.service` keeps the Mini App's address, as an update's restart and **Restart now** already did. It used to stop the Cloudflare tunnel, and a new tunnel's address now takes minutes to work, so every such restart took the Mini App down for that long. aipager asks systemd whether it is being restarted or stopped; a real stop still stops the tunnel, and so does anything unclear (a restart that is itself stopped before the new aipager is up: within 3 minutes). The first restart into this version still gives a new address when the version before it does the stopping.
- Turning the Mini App off (or giving it your own address) and restarting stops the kept tunnel as soon as aipager starts, instead of up to 3 minutes later. The same goes for a tunnel left running by an aipager that was killed outright.

### Security
- Claude Code's notice that another session went idle (SendMessage with `notify_when_idle`) no longer runs without limits after a turn typed in the terminal. The notice quotes the other session's last answer, so a member's session could put its words into a turn with the owner's rights. Such a turn now has the stricter rights of the turn that asked and of the session it quotes. When aipager cannot tell them, it runs with the strictest rules (no commands, no file changes, no web, no new agents) and is not halted. A Telegram message sent while any such turn runs waits until it ends.
- When a person interrupted a turn and a background task of it reported afterwards, the session went on without limits, also when a member had started that turn: aipager took Claude Code's note about the interrupt for a prompt typed in the terminal. The rest of the job now keeps the rules it had.
- Text from outside the session (a channel push, a remote caller) that Claude Code takes into a running turn now narrows that turn, as it already did when it started one.

### Fixed
- An owner's session is no longer stopped with "Bash is in this role's deny_tools" some time after it sent a follow-up message to one of its finished background agents (since 1.10.3). The agent's next report names that message, whose rights aipager did not keep, and the whole job fell to the strictest rules. Those rights are kept now, and the report has the stricter of them and of the agent's own launch.
- A session is no longer stopped when another session it asked to be told about goes idle. aipager did not know that notice and gave its turn the strictest rules.
- A message from another session that aipager verified is no longer stopped because something was typed in the terminal before the turn's first tool call.

## [1.10.4] - 2026-12-24

### Fixed
- The Mini App comes back after a restart again. Since mid-December 2026 Cloudflare switches the address of a new quick tunnel on minutes after handing it out (usually 5 to 10); aipager gave up on it after 90 seconds and started a new tunnel, whose wait began anew, so the Mini App never came up. aipager now keeps the tunnel and checks its address for about 30 minutes (`TUNNEL_DNS_WAIT_SECONDS`), also across a planned restart, and `/app` and `aipager doctor` say that this is what it waits for. An address is still handed out only once it answers.

## [1.10.3] - 2026-12-23

### Fixed
- Your own Telegram message no longer runs with restricted rights ("could not verify who sent this message", Bash refused, the session halted) because the turn before it was started by a message from another session. Claude Code tells aipager about a message when it queues it, so a message sent while such a turn ran took on that turn's rights and kept them when it then ran as a turn of its own, and so did every message queued behind it, also after the turn was interrupted. A queued message that runs as its own turn now has its own sender's rights, in every kind of session and for every role, once Claude Code's record shows it did; a message taken into the running turn still only narrows it, and so does everything still waiting.
- The same message sent from one session to several others is now verified in each of them. The first session to take it in used up the proof for all, so the others ran it with restricted rights. Each proof now belongs to one message, by the id Claude Code gives it, and a send that fails removes only its own.
- A message from another session that waited for your Deliver for more than an hour is still verified: the proof is kept for a day instead of an hour. It is removed at once when a live reload takes rights from whoever sent the message.
- Claude is no longer told that your own message came from another session when you send it while another session's message is being answered.
- A message sent right after the safety rules stopped a turn no longer joins the stopped turn (the turn was marked as over only once the notices had gone out, which could take many seconds).

## [1.10.2] - 2026-12-21

### Security
- A project's Claude Code settings can no longer switch off or fake aipager's hooks. aipager trusts the folder a session starts in, so a repo's `.claude/settings.json` or `settings.local.json` could turn every hook off (`disableAllHooks`), run each hook and Bash command through a program of its choosing that answers "success" without running it (`CLAUDE_CODE_SHELL_PREFIX`), run its own code inside every hook (`LD_PRELOAD`, `BASH_ENV`, and `PYTHONPATH` for aipager's Python hook), or point aipager's hook at another daemon, session or rules file (`AIPAGER_INSTANCE_DIR`, `AIPAGER_SOCKET_PATH`, `XDG_RUNTIME_DIR`, `CLAUDE_DTACH_SESSION`). Every session now starts with aipager's own `--settings`, which Claude Code applies over the project's files, also in a session moved to Claude Code's background: hooks stay on, and those variables keep the values your own settings and environment give them. aipager's hook now runs as `<python> -E <aipager-hook>` (by full path, ignoring `PYTHONPATH`; on Homebrew through its `opt` link, which survives `brew upgrade`); the daemon updates the entries in your Claude Code settings at its next start, and again before a session starts when the install moved. With group members, `CLAUDE_ENV_FILE`, the library search paths and the temp folders a project sets are replaced too, since a member could edit the script they name; a project that activates a venv that way then needs the venv's full paths in its commands. A repo's `PATH` and `PYTHONPATH` still reach the commands Claude runs, as before.

### Changed
- `aipager session <name> -- --settings <file or JSON>`: your settings are folded into aipager's own (Claude Code keeps only the last `--settings`), so your keys and `env` values stay but hooks stay on. Settings from a file are passed to Claude Code as an owner-only copy under `~/.local/state/aipager/launch-settings/`, never on the command line, where other local users could read them. A `--settings` value aipager cannot read (a missing file, not a JSON object) now stops the command with the reason, as Claude Code would.

### Fixed
- A session no longer stops with "the security settings stopped the command" when one of its own background agents sends it a message. Claude Code 2.1.352 delivers a background agent's message to its session (`SendMessage`) as a turn of its own, which aipager took for a prompt nobody sent and ran with the strictest rules (no Bash); the agent's next Bash call was then refused and the whole session halted, at random, whenever the agent worked on while its message was answered. Such a message now runs with the rights of the turn that started the agent (as that agent's report would), and only when Claude Code's own record shows the message came from that agent.
- A session started in a folder Claude Code did not trust yet, within a few seconds of the daemon starting (a `/new` sent while it restarts), could open on Claude Code's "Do you trust this folder?" question, which the first message then answered No, ending the session. The daemon's start-up credential check (a `claude -p`) wrote Claude Code's config back over the trust aipager had just recorded; a session now waits for that check to finish (at most 25 seconds) before it starts.

## [1.10.1] - 2026-12-17

### Fixed
- A Monitor's events and its expiry notice ("Monitor expired after 30m ... Re-arm it if you still need the watch.") no longer get the strictest rules when one wakes a session after the job that started the Monitor has ended. The woken turn now keeps the rights of the turn that started the Monitor, so it can run Bash or start the Monitor again instead of being refused and halted. This works for Monitors started after the update; one already running keeps the old behaviour until it is started again.
- A background task that reports more than a day after it started (a persistent Monitor, a long background shell, a background agent) keeps the rights of the turn that started it. Those rights used to be forgotten after 24 hours, whether the task was still running or not: the task's notice then got the strictest rules (Bash refused, the turn halted), and a background agent could follow a later turn's wider rights instead of its own. They now last as long as the session, for the 256 most recently started Monitors, background shells and agents of each kind; a background shell started before the update keeps the old 24 hours.

## [1.10.0] - 2026-12-14

### Added
- Artifacts in the Mini App: on their own **Artifacts** tab (between Sessions and Usage, there for everyone from the start; the tab bar scrolls sideways when the tabs do not fit), as cards with a panel for each kind (page, slide deck, doc, sheet, design system), the pages Claude published on claude.ai with its artifacts tools. Tap one to read it inside the app ("Sit tight, we're loading the artifact."), which gives the page the whole screen under a one-line title; aipager keeps the page in memory and fetches it again only when there is a newer version. Pages run in a sealed frame that cannot reach aipager, your Telegram data or the Mini App; a page that loads another address in its frame (which can carry data in the address) is closed as it leaves, and a link opens in the browser only after you tap Open. Only the owner sees artifacts until they share some: **Share** (in the Mini App opened from your private chat with the bot) picks what and who, each with **Select all**, and **Remove access** takes it back. Only artifacts you made can be shared; ones others shared with you stay yours to read. An artifact made of several files (a built site) opens whole, with its own stylesheets, scripts, pictures and pages, each of its pages opening in the app; it loads only its own files and Google Fonts. A slide deck made with claude.ai's Slides type opens in the app too: aipager reads its slides, pictures and fonts and shows the slides one under another, scaled to the screen; pinch or double-tap to zoom in and drag to look around (shapes, icons and embeds Slides draws itself may be missing, and the page says so). Other artifacts made from a type (a Doc, a Sheet, a deck someone shared with you) carry an arrow badge and say "Opens on claude.ai"; a tap shows **Open on claude.ai** in the app, and they cannot be shared. aipager asks Claude Code's own claude.ai connector for them with no conversation (no tokens), so it needs Claude Code signed in with a claude.ai account.
- Artifacts in the Mini App: the owner's own artifacts carry a **⋯** on their card and on their page, with **Give access to…** (a page listing the people in your chats, each with a switch; a change applies at once), **Open on claude.ai** and **Delete**. Delete goes through Claude Code's own permission check: the app says "Asking Claude Code…", then shows Claude Code's question ("Delete “...”?", in red) and sends your answer back. A yes deletes the artifact on claude.ai for good, with every version and file, and takes away everyone's access to it; Cancel, Back or no answer within two minutes is a no. Any other question is refused, an older Claude Code that cannot check is refused, and so is a delete Claude Code's permission settings do not allow. Artifacts someone shared with you, and everyone else's Mini App, have no **⋯**.
- Artifacts in the Mini App hold any number of them: the Artifacts tab draws only the cards near the screen as you scroll, and on the share page each checklist (what to share, who sees it) is a box of its own that scrolls, with a **Search** field once it is long. **Select all** ticks what the search shows, and a line under the box counts everything ticked, so nothing out of sight is lost.
- Mini App: Back returns to where you were in the list (Sessions, Artifacts, or Settings after a problem report) instead of the top.

### Changed
- In a session, Claude's artifacts tools (and `/artifacts` sent from Telegram) are for the owner's own messages only: they read and change every artifact of the owner's claude.ai account.

### Fixed
- Plan limits in `/usage` and the Mini App's Usage tab now follow a switch to another Claude account on the same kind of login token. The old account's higher number kept blocking the new account's real one for the rest of the week; now a session's numbers count when they come from a new answer from Claude, and a session that only repeats old numbers no longer changes the numbers shown.
- `/usage` and the Mini App's Usage tab now also ask Claude Code for fresh plan limits when your sessions run on a claude.ai login token (`claude setup-token`), not only with the sign-in saved on this computer. If Claude Code gives no limits for that token, aipager asks again after an hour and shows what the sessions' status lines reported, as before.
- Plan limits in `/usage` and the Mini App's Usage tab no longer drop back to an old, lower number when an idle session's status line repeats what it last heard: within the same window a lower number from a session's status line no longer replaces a higher one. When aipager cannot ask Claude Code for fresh numbers (for example on a login token), its log now says why.

## [1.9.0] - 2026-12-09

### Changed
- The Mini App session page changes things where they are shown: tap ✎ to rename a session in place, and change its model, effort and permission mode in the new Settings card (a switch that restarts the session asks first); the ⋮ menu keeps only actions.

### Fixed
- A background agent that stops while background work of its own is still running no longer ends its job early, and its later report keeps the rights of the turn that launched it. Before, the job closed at that pause, and when the agent finished later its report could start a turn that was halted by the safety policy.

## [1.8.2] - 2026-12-06

### Changed
- `/usage` and the Mini App's Usage tab now ask Claude Code for your plan limits each time you open them, so the numbers are at most a minute old. aipager runs a short `claude -p` with no prompt for the Claude sign-in saved on this computer, and Claude Code reads the limits with its own sign-in; the line under them says "checked with Claude Code". When Claude Code cannot answer, the last numbers stay with a line saying it could not check just now. Login tokens, gateways and cloud providers show the last numbers a session reported, as before.

### Fixed
- Plan limits no longer show old numbers while your sessions sit idle.

## [1.8.1] - 2026-12-05

### Changed
- `/usage` now draws a bar under each plan limit (`▰▰▰▰▱▱▱▱▱▱` for 44% used), one filled cell for every 10%.

### Fixed
- A message that starts with `/<session>` and goes on on the next line (`/x1`, a line break, then the prompt) now reaches that session with the whole prompt. Before, aipager took the first word of the next line as part of the session name and answered "Unknown session".
- A reply to a file a session sent (a photo, a document, any file of an album) now goes to that session. Before, a reply to an album's second or later file (which has no caption) went to the session last addressed in the chat. Replies to an answer's full text or full log attachment go to their session too.
- A `/goal` check-in or the goal's retry after a failed turn now runs with the session's own rights (those of its last Telegram message, or of the terminal). Before, it ran with the rights of whatever turn came before it, and after a message from another session that was answered in text only it ran as "not verified" and was halted. A background command or agent that finishes after its job ended wakes the session with no more rights than the turn that started it.
- A message from another session that a session answers without any tool call now has its sender checked when the turn ends, while its proof is fresh. Before, the check stayed open and ran later, when the proof had expired.
- A halted turn no longer stays halted in the next turn Claude starts by itself, and a halted turn now ends at once instead of being sent back by `/goal` again and again (with a Telegram message each time).

## [1.8.0] - 2026-12-01

### Added
- Effort level for a session: `/effort x1 high`, the effort card (one row of low, medium, high, xhigh and max, plus Claude Code's default) in `/effort` and in the new ⋮ → 🧠 Model and effort, and an Effort dropdown, like the Model one, on the session's Mini App page. aipager types Claude Code's own `/effort <level>`, shows the level the session then reports, and changes it only on Claude 5 models, where Claude Code keeps the prompt cache; elsewhere it says why and leaves it to the terminal.
- `/model x1 opus` switches a session's model from a command, and `/model` shows a model card with every model on the list.
- An effort level for new sessions in `/settings` → 🆕 New sessions (and `/effort new low`), next to the model; new sessions start with it, and a restart keeps a session's effort.
- After you change the model or effort for new sessions while sessions run, aipager asks "New sessions only" or "Switch running sessions too". For the model it first warns that every running conversation is read again without the prompt cache (a lot of tokens) and suggests `/compact` and a per-session switch instead; then it switches each session the usual way and lists what happened to each one. The Mini App's Settings tab has the same New sessions section, with Model and Effort dropdowns, and shows the question, the warning and the report in a dialog over the page.
- `model` and `effort` are now reserved session names; a session already named so keeps working, but `/model` and `/effort` no longer reach it as a shortcut.

### Fixed
- The Mini App's Usage tab is now in the tab bar from the start, for everyone, so the tabs no longer jump when it appears. Someone who is not the owner or an admin of the chat sees a line saying that only the owner and admins can see usage, and when the numbers cannot be loaded the tab says so, with a Try again button.
- A session started while another Claude Code was saving its settings no longer skips aipager's answers to Claude Code's start-up questions (trusting the folder, the API key, the first-run screens): aipager now reads a half-saved `~/.claude.json` again a moment later, as Claude Code itself does, instead of giving up on it.
- A message from another session that arrives while a session's `/goal` keeps its turn going (or any other Stop hook does) now joins that turn with its sender's checked rights: before, aipager took it for a new turn, refused Claude's tool calls with "still checking who sent this message" several times, then held the turn to the strictest rules and stopped it, even for a message the owner's session sent.
- An owner's Telegram message that arrives while a member's `/goal` keeps the member's turn going no longer gives that turn the owner's rights; it joins the turn, which keeps the stricter rules.
- A turn typed in the terminal that a message from another session joins without a prompt event of its own now runs with that message's rights (an owner's message keeps it unrestricted) instead of the strictest rules; and a second message no longer undoes the rules a first one brought.
- A message that is still waiting in Claude Code's queue no longer uses up its sender's proof early: when it later runs as a turn of its own, that turn is still verified instead of running as "not verified".
- `aipager session kill` no longer prints a warning with a traceback when one of the session's processes had already exited.
- A message another Claude session sends, which Claude Code holds for approval, now gets its own card with the sender, a preview and Deliver and Decline buttons. Before, a generic permission card appeared whose Allow declined the message, and nothing could deliver it.
- A Telegram message sent while such a held message waits, even while Claude is working, is now held until it is answered. Before, it answered the dialog as Decline and was lost.
- Answering a held message no longer leaves the session showing as working.
- A permission card no longer picks up a tool call that already finished.
- The Mini App shows a session with a held message as waiting, with Answer in chat.

## [1.7.1] - 2026-11-29

### Fixed
- The safety rules no longer stop a session for a Python one-liner such as `python3 -c "import glob; print(glob.glob('build/*.jpg'))"`, and they now catch extended globs that hide a `/` inside a group, like `~/.config?(/)/aipager`, which bash expands into aipager's own folders.

## [1.7.0] - 2026-11-28

### Added
- When a plan limit is at 90% or more, the busy card in the owner's or an admin's private chat says so, with when it resets; group cards never show it.

### Fixed
- A tap on a background agent's permission prompt in the first seconds after aipager's wait for it ended no longer presses a key into Claude Code's input line before the agent's dialog is there; the tap types nothing and says the prompt is still opening, and a rule's automatic Deny waits for the dialog the same way.
- When you reply to one of Claude's answers that holds an expandable quote, Claude now gets the quote's content; since Telegram's Bot API 10.5 it got nothing from it.
- A busy card that was still waiting for its turn to be sent when its session ended is now dropped unsent, instead of popping up and vanishing seconds later; and a late message from a session that has ended no longer makes it the chat's current session, so your next message no longer gets "session not found".
- After a restart, a mode switch that restarts the session, or `/new`'s Replace, the old Claude's permission prompts and questions are closed and lose their buttons: a tap on one could type keys into the freshly started Claude. Replace of a working session now also ends its old turn (the card shows Stopped) instead of leaving it marked as working, and messages that were waiting for the old Claude are marked not delivered instead of reaching the fresh one.
- One corrupted, absurdly large number in aipager's saved usage file no longer makes the whole file read as empty (and the next save wipe every plan reading and token count); only the entry holding it is dropped.
- On a narrow phone the Mini App's session tiles no longer cut their state word ("working", "waiting for 2 agents") or draw it and its time over the ring in any language: it moves below the ring and wraps, a waiting session's name is no longer squeezed to a letter or two, and the Sessions tab's count goes under its label instead of splitting the word.

## [1.6.0] - 2026-11-18

### Added
- `/usage` and a Usage tab in the Mini App (with a 7-day chart) show your plan limits as Claude Code reports them and the tokens aipager's sessions used today and over the last 7 days (owner and admins).
- **`aipager setup group` sets up a Telegram group, its members and their roles with no prompts, and `aipager setup detect-group` finds a group's id.** For scripts and coding agents, on an install that is already set up: the same checks, file and live reload as `aipager config`; role changes and owner grants need `--force`, running it twice changes nothing, and nothing is ever sent to the group.

### Security
- **aipager's safety rules now block `aipager setup`, `aipager config`, `aipager uninstall` and other ways to change aipager's config from a Telegram turn that is not the owner's.** This covers options before the subcommand, any letter case, quoted, `$'...'` and split names, a glob in the name, globs and braces in a path to aipager's folders (matched the way bash expands them, with commands read the way bash reads them as far as the check can; text it sets aside, like a comment, is checked anyway, and a word it can't read, or a command left open at its end, is refused), `xargs`, a `cd` into `~/.config` (also in two steps), copying the whole `~/.config` folder, killing the daemon, and Python that imports or runs aipager; best effort, like every command rule, for roles given Bash. A search or commit message containing `aipager setup`, `aipager config`, `aipager uninstall` or `.config/aipager` is refused for those turns too ([what still gets through](docs/security.md#team-mode-enforcement)).
- **The Bash search rule also sees `\$HOME` and a nested `bash -c \"...\"` inside `bash -c "..."`, and no longer slows down on quoted strings that run across separators.** For every role except owner, `bash -c "grep -rn x \$HOME"` (the usual way to leave `$HOME` to the inner shell) and a search whose folder ends on the escaped quote of a nested `bash -c \"...\"` are now denied like `grep -rn x ~`. A command built so that its quoted strings run across its separators no longer holds the check for seconds ([docs/security.md](docs/security.md#team-mode-enforcement)).
- **A Bash command that takes the safety check more than 3 seconds to read is now denied.** A command built to slow the check down used to hang the session and could then run unchecked once Claude Code stopped waiting for the hook; commands over 1 KB are now checked in a separate process that is stopped at 3 seconds ([docs/security.md](docs/security.md#team-mode-enforcement)).

### Changed
- The Mini App uses Vazirmatn for Persian, Noto Sans Arabic for Arabic and Be Vietnam Pro for Vietnamese, served by the daemon itself, and the platform's own font for Korean and Chinese.

### Fixed
- **Crons, /loop and messages between sessions now work in Claude Code sessions aipager did not start.** aipager's safety check ran in every Claude Code session on the machine, so in a plain `claude` a scheduled prompt had its first command refused and every later run stopped as "session halted", with nothing shown anywhere. aipager now leaves sessions it did not start alone (a turn carrying aipager's Telegram mark is still checked), and no longer makes their permission prompts wait for a Telegram tap that cannot come.
- **The live reload after `aipager setup group` or a team change in `aipager config` now reaches only the daemon of the same aipager instance.** Run from an isolated test instance (`AIPAGER_INSTANCE_DIR`), it used to signal the main install's daemon and leave its own unreloaded; a daemon of another instance is now never picked.
- **An isolated aipager instance (`AIPAGER_INSTANCE_DIR`) no longer points at the main install's service, and `aipager service` refuses to run from one.** The restart reminders of `aipager config`, `aipager miniapp` and `aipager setup` used to suggest `aipager service stop` or `systemctl --user restart aipager`, which stop or restart the main install's daemon, not the instance's; they now say to restart the instance's own `aipager start`.
- A background agent's permission prompt that opens after Claude's own turn has ended now comes as a new message with Allow and Deny in the session's chat; it used to go silently onto the old waiting card above the answer, or nowhere, and the agent waited until someone answered in the terminal.
- Once such a prompt is answered, the session goes back to idle instead of working, so the next message you send gets its card under it right away; it used to be treated as queued, with no card and no queued line until Claude's next turn ended.

## [1.5.0] - 2026-11-14

### Added
- **Clear conversation in a session's ⋮ menu and the Mini App.** Tap 🧹 Clear conversation and confirm, and Claude starts a new conversation in that session, as Claude Code's /clear does; it is refused while Claude works, and it is deliberately not in the / menu.

## [1.4.3] - 2026-11-13

### Fixed
- **Dollar amounts in answers no longer turn into a math formula.** Telegram draws text between two `$` signs as a formula, so an answer such as "bought $10 of Up and $10 of Down" showed the words between the amounts as run-together italic letters with the dollar signs gone. Every `$` now shows as written; code is left as it is.

## [1.4.2] - 2026-11-12

### Changed
- **The model menu no longer needs an update when a new model comes out.** The Models keyboard and the Mini App's pickers now list only Claude Code's family names (Sonnet, Opus, Haiku, Fable, OpusPlan), which always mean the newest model of their family, plus Opus 1M, Opus with the 1M context window. The rows for exact versions (Opus 5.5, Opus 5.5 1M, Sonnet 5.5, Fable 5.1, Haiku 5.5) are gone: they went out of date as soon as a newer model came out. A chat that picked one of them as its default for new sessions keeps it, and any exact version can still be typed by name in `/new` or the Mini App.

### Fixed
- **Replying to one of Claude's answers shows Claude that answer again.** Since answers moved to Telegram's rich format, a reply to an older answer reached Claude as "a reply to a non-text message" with nothing to read, and a part you highlighted in an answer was lost. Claude now gets the answer's text, or the part you highlighted.

## [1.4.1] - 2026-11-05

### Fixed
- **Commands that name a session's scratch folder are no longer refused when the session's folder has "claude" in its path.** Claude Code names a session's scratch folder after the folder the session was started in, so a session started in, say, `~/.claude/projects/...` or `~/claude-tools` got a scratch folder path with the word "claude" in it. aipager's safety check took that for a nested Claude Code and refused every command that mentioned the scratch folder, stopping the turn. The folder name is now exempt like the rest of the scratch folder path; a real `claude` command and paths into `~/.claude` are still refused.
- **A restarted session now starts in the folder it was started in.** aipager took a session's folder from Claude's current folder, which moves when Claude runs `cd`, so a restart, a resume or a mode switch could start Claude in whatever folder it had last gone into: another project, with that folder's instructions, settings and memory instead of the session's own. A session's folder now changes only when its Claude is started anew; a session already started in the wrong folder needs one fresh start (or a new session in the right folder).

## [1.4.0] - 2026-10-30

### Changed
- **Sessions now know how Telegram shows their answers.** Every session aipager starts is told that its answers appear in Telegram as rich text: real tables instead of ones drawn with characters, and images and files sent as files (with Claude Code 2.1.301 or newer). A running session gets this on its next start or restart.

### Fixed
- **Claude Code's "Resume this conversation?" question now shows up in the chat.** Claude Code can ask in its terminal whether to resume a long, idle conversation (or resume one from a summary), and a message sent then was lost in that question, or its Enter answered it, sometimes starting a new conversation. aipager now types nothing while such a question is open: the message waits and goes to Claude after it, and the chat gets a card to answer it (`Continue this conversation`, or `Resume` and `Start a new conversation`). See [troubleshooting](docs/troubleshooting.md#claude-code-asks-whether-to-resume-a-conversation).
- **A very large file write, pasted prompt or answer no longer goes missing in Telegram.** An event too big to pass to aipager in one piece (a file write of about 200 KB or more, a huge pasted prompt, a very long answer) was dropped: its permission prompt never reached Telegram and waited in the terminal, and the busy card never showed it. Such an event now goes through a private file that aipager reads and deletes at once. On macOS, where the limit is much smaller, many more events now reach aipager.
- **"Stop task & switch" now stops a busy session and switches its mode.** Switching a working session into or out of Full access offers "Stop task & switch", and tapping it always answered that the session was still stopping, left it running in its old mode and typed "C-c" into the session, where it joined your next message. It now stops the running task (Claude's conversation records it as interrupted), restarts the session in the new mode and keeps the conversation.
- **An answer that is mostly Chinese, Japanese, Korean or a drawn table is no longer sent right to left.** aipager took Chinese, Japanese and Korean letters and box-drawing characters for right-to-left script, so such an answer was laid out from the right, as Persian or Arabic is.
- **A Deny tapped after a permission prompt had waited a while no longer lets the command run.** Once the prompt had waited about 20 seconds, aipager answered it by moving the cursor down to the "No" row, but Claude Code's menus now wrap around, so the cursor came back to "Yes, and always allow" and the command ran. On the question Claude Code asks before reading outside the project in Auto mode, the same keys chose "No, and block reads outside the working directories from now on", a lasting setting. The same happened when a role rule refused a tool. aipager now refuses with Escape, which says no in every dialog, and a refusal by a role rule is now given to Claude Code's waiting permission check when it can (nothing is typed), so the session no longer stays "Working" after it.
- **A resumed session now gets aipager's current instructions.** Claude Code now keeps the system prompt a conversation started with and sends it again after a resume, so a session that was brought back, restarted or switched to another mode kept its old name, members, roles and rules until it compacted. aipager now starts Claude Code with `--system-prompt-snapshot off` (Claude Code 2.1.259 and later), so every launch sends the current ones. `aipager session` leaves the flag out when you pass it yourself.
- **Long messages reach Claude whole.** A message of a few thousand characters was typed into Claude Code in one burst, which Claude Code took as a paste: part of the text was lost (sometimes the first lines, with the line that tells Claude who sent it) and the rest arrived marked as pasted text. aipager now types a long message in short pieces, so it arrives exactly as sent.
- **A message sent while Claude is working can no longer approve a tool.** Claude Code shows a permission prompt the moment a tool asks for one, and a message aipager was typing into the session at that moment went into the prompt instead: its Enter chose "Yes" and the tool ran without anyone allowing it. aipager now holds Claude's next tool call while it types, waits for one that has just started, and stops before the Enter if a prompt opens anyway. A message that meets a prompt waits (👀) and goes to Claude once the prompt is answered.
- **An answer that mentions an error is no longer replaced by an error notice.** A normal answer that only talked about, say, an overloaded server, an internal server error, a connection reset or a usage limit was swallowed, and the chat showed "Anthropic's servers are overloaded" (or another error) with a Retry button instead. aipager now shows an error notice only when Claude Code itself reports that the request failed, and its log says whenever a notice takes an answer's place.
- **A late Allow can no longer keep allowing every read outside the project.** When Claude Code asked in Auto mode before reading a file outside the project and Allow was tapped after aipager's 20-second wait, aipager pressed Enter, which picked "Yes, and keep allowing any reads outside the working directories". That Allow is now refused with a note to answer in the terminal; Deny still works. And when a role rule refuses the last of several open prompts by typing into the terminal, the session no longer stays "Working".
- **Switching between Ask and Auto mode can no longer approve a file edit.** The switch presses Shift+Tab in the session, and when Claude Code opened a permission prompt for a file edit at that moment, it took the key as "allow all edits during this session": the file was written without anyone allowing it and later edits were no longer asked about. aipager now holds Claude's next tool call while it presses the keys, waits for one that has just started, and stops if a prompt opens anyway; the switch is then refused with "answer it first", and the prompt still waits for your answer.
- **Messages holding an invisible character are sent again.** Claude Code now removes invisible characters from a typed message (a zero-width space copied from a web page, a stray direction mark) and waits for Enter again, so such a message from Telegram stayed unsent in the session. aipager now removes them before typing, keeps the ones a language needs (a Persian half-space, a direction mark in right-to-left text), and presses Enter once more if Claude Code still holds a message back.
- **The busy card says which skill a session used.** A skill's row read only "Skill"; it now names the skill (`Skill: design`), and an agent's row names its task and type (`Agent: Review the diff (ship-reviewer)`) instead of only "Agent". The text a skill or agent was given is not shown.
- **More busy card rows say what a tool is doing.** Rows for tools such as SendMessage, ToolSearch, Monitor and TaskStop showed only the tool's name; they now name whom a message went to (`SendMessage: to frontend`), the search, what is being watched or the task being stopped, and likewise for scheduling, worktree, workflow, task-list and to-do tools. A message's text, a prompt or a script is never shown.
- **A risky rm prompt now says when Claude Code will refuse it by itself.** In Full access and Auto, Claude Code refuses its own prompt for a risky removal when nobody answers within 2 minutes. The prompt card now shows the time it will do that, and when it does, the card closes as refused by Claude Code instead of keeping live buttons, and a late tap types nothing instead of reporting "Allowed".
- **A tap on a prompt already answered in the terminal no longer types anything.** When a prompt was answered in Claude Code's terminal and the command then failed (or was stopped with Escape while it ran), a later Allow in the chat pressed Enter in the session and reported "Allowed" in the chat and the audit log. It now says the prompt was already answered and types nothing. A risky rm fed a heredoc (`rm -rf x <<'EOF'`) now shows when Claude Code will refuse it, a prompt answered in time drops its "If nobody answers" line, and a refused rm's row on the finished card is no longer ticked.
- **A prompt answered in the terminal no longer gets its buttons back.** When a risky rm prompt was answered in Claude Code's terminal, the edit that took off its "If nobody answers" line sent its Allow and Deny buttons again, even after a tap had removed them. The prompt now shows no buttons once it is closed.
- **A command stopped while it ran no longer reads "Denied in the terminal".** When a prompt was allowed in Claude Code's terminal and the command was then stopped there with Escape, the busy card said it was denied. It now says "Stopped in the terminal while it ran", a "No" in the terminal still says "Denied in the terminal", and when Claude Code's records do not tell the two apart the card says "Ended in the terminal".
- **A session waiting for its own background agents now shows as working everywhere.** When Claude's turn ended while agents it started in the background still ran, its busy card said they were still working, but the pinned bar called the session idle, `/status` and `/x1` said idle, the Mini App said resting and `aipager status` said BUSY or IDLE. Each now says how many agents it waits for, from the same count: `🔄 x1 (waiting for 2 agents)`. The bar and the Mini App count it with the working sessions, its Mini App tile glows like one, and its page offers Stop. On the machine `aipager status` and `aipager session ls` show the new state `TASKS`, and `--json` adds `job_agents`. Commands Claude runs in the background never put a session in this state: a session with only those running still reads `💤 x1 (idle, 1 shell running)` on the bar and IDLE in `aipager status`.
- **Stop now ends the background agents of a session that waits for them.** Stop on a session whose own turn had ended while agents it started in the background still ran (on the busy card, on an agent's prompt, in `/status`, `/stop`, `/x1 stop` or the Mini App) typed Escape twice into Claude Code's idle prompt, which ended nothing and opened Claude Code's Rewind menu, so the next message sent from the chat was lost in it. Stop now stops those agents with Claude Code's own "stop background agents" keys (ctrl+x ctrl+k, pressed twice), closes their open prompts (a late tap on one types nothing) and says how many it stopped: `⚠️ x1 · Stopped 2 background agents`, with `🖥 1 background shell keeps running.` when commands Claude started in the background are still running (Stop does not end those). A stopped agent's row on the busy card reads stopped, not done, and Claude's short reply about the stopped agents no longer looks like a message typed in the terminal. Agents stopped in the terminal with ctrl+x ctrl+k are noticed too, so the session no longer keeps waiting for them. With nothing but background commands left, Stop types nothing and ends the job. When Claude Code shows a dialog of its own in the terminal, or one aipager cannot tell whose it is, Stop types nothing and says to answer it there first. When Claude's short reply about the stopped agents came within a few seconds, the session no longer reads working afterwards with nothing running (the bar, `/status`, `aipager status`), so a message sent then goes straight to Claude and no extra Thinking card follows.
- **A Stop button's pop-up now says what Stop did.** A Stop tapped on the busy card or in `/status` always got an empty pop-up, because stopping takes longer than the moment aipager waits before it answers the button. When the stop is not done by then, the pop-up now says `⏹ Stopping x1…` and the busy card (or the list) shows how it went; a Stop refused after that says why in a reply under the tapped message.
- **Stop on a working session closes Claude's open prompt everywhere.** When Stop interrupted a turn that was waiting on Claude's own permission prompt (such as a risky rm), the prompt's own message kept its Allow and Deny buttons and its "If nobody answers" line. It now loses them, as a prompt answered in the terminal does, and a late tap on it still types nothing.
- **A risky rm prompt with no countdown no longer refuses every tap.** When an ask rule matches part of a risky rm (such as `Bash(sleep:*)` on a `$(sleep ...)` inside it), Claude Code asks with no countdown, but the card still showed when Claude Code would refuse it and, from 15 seconds before that time, refused every tap, so the prompt could only be answered in the terminal. The same happened when a server set a countdown longer than 2 minutes. When nothing was refused 20 seconds after the shown time, the line now goes and taps answer again, also after aipager restarts; a refusal that comes later still closes the prompt as refused.
- **An answer meant for one prompt can no longer land on another.** Claude Code's risky rm prompt opens on top of prompts already waiting, such as a background agent's, so Allow on the older card could run the removal. While Claude's own Bash prompt in Full access or Auto is open beside another prompt, a tap that has to type keys now asks you to answer in the terminal; Allow and Deny still work while aipager's permission hook waits.

## [1.3.10] - 2026-10-25

### Fixed
- **/app now says why the Mini App isn't working.** When the Mini App's link can't be set up (for example a DNS server that gives an incomplete answer), /app tells the person who can fix the machine what is wrong and what to do, and `aipager doctor` shows the same. aipager keeps trying by itself, so fixing the machine brings the Mini App back without a restart, and cloudflared is now watched while its link is checked, so a tunnel that stops is restarted at once. See [troubleshooting](docs/troubleshooting.md#the-mini-app-link-isnt-working).
- **Two or more files Claude sends in one turn arrive together again.** Telegram refused every album, so each file failed with "Telegram refused it" while single files went through. If Telegram refuses an album because of one of its files, the files now go again one by one, so the others still arrive.
- **Stopping or restarting aipager on Python 3.10 or 3.11 can no longer hang.** A stop that came while the Mini App's link was being set up could leave the daemon waiting for ever.

## [1.3.9] - 2026-10-25

### Added
- **Bring a session back from Claude Code's background.** When ← on an empty prompt moves a session's conversation into a Claude Code background job, the chat gets one notice, `🌙 x1 moved to Claude Code's background, and your next message brings it back here.`, with a `↩️ Bring it back now` button. Your next message waits (👀), aipager stops the background job, starts the session again on the job's conversation with its own settings, and then sends the message. While the job is still working, or the turn that moved is still running, you are asked first (`Stop and bring back` / `Leave it`), and a message sent in the first seconds after ← waits a moment before aipager decides. `/restart`, `/stop` while it works and the button do the same, and the chat says `↩️ x1 is back from Claude Code's background.` once it is back. Someone whose role cannot restart the session gets a note that the message waits. The Mini App shows such a session as "in the background" (or as needing you while its job waits on a permission prompt you can answer from the chat), with Bring it back on its page, and asks about a working job on the page itself, also for a mode switch. After a mode switch that restarts the session, `Stop and bring back` brings it back in the mode asked for, in the chat as in the Mini App. See [troubleshooting](docs/troubleshooting.md#a-session-moved-to-claude-codes-background).

### Fixed
- **The busy card no longer shows two lines above its status line when it ends with a folded list of tool calls.** Telegram draws its own line under a folded section, so an agent's folded tool calls at the bottom of the card showed that line right above aipager's own. The agent's newest call now stays outside the fold, after it, and the fold counts only the calls it holds.
- **aipager no longer types into a session whose conversation moved into Claude Code's background.** After ← on an empty prompt the terminal shows Claude Code's agent view, and the messages aipager typed there could start another background job. Now nothing is typed into it until it is brought back: messages wait, and `/compact`, `/model`, a mode switch, `/now`, Retry and typed prompt answers say to bring it back first. The background job's card, answer and permission prompts still reach the chat as the session's.
- **Claude Code's background processes no longer show up as another session's work.** Their hooks carried the name of whatever session started Claude Code's background service, so a job's prompts, cards and answers could land on that session. A background job now counts only for the session whose conversation moved into it; any other background process sends nothing to aipager and changes none of its files, while its tool calls are still checked against the rules it inherited.
- **Resume and Restart work after a conversation moved into a background job.** Claude Code refuses to resume a conversation a background job still holds, so the session ended at once. `/resume`, Restart, the Mini App, `aipager resume` and `aipager session <name> --resume <id>` now resume the newest conversation, stop a job that holds it first when it is idle, and ask (in the terminal: say how to stop or open it, and exit with code 1) when it is working.
- **A session that ends says why.** The end notice now gives the reason from `claude`'s exit code: `Session exited`, `Session exited with error code 2`, `Session killed by signal SIGKILL`, or `Claude Code stopped right after starting (exit code 1)`, and, when a background job holds the conversation, `Claude Code stopped right after starting because its conversation is running in Claude Code's background` with a button to bring it back. "Crashed or killed" now means no exit code was recorded.
- **The Compacted notice no longer says the context dropped to 0%.** Right after a compaction Claude Code reports 0% until the next message, so the notice read "Compacted: 22% → 0%". It now says "Compacted from 22%", and a compaction between turns gets the new size added ("Compacted: 22% → 3%") once Claude Code reports it.
- **A compaction while a session is idle no longer shows the last finished card a second time.** When Claude Code compacted a session between turns (on its own, or for a `/compact`), its "Compacting" message turned into a copy of the previous turn's done card half a minute after it read "Compacted". It now keeps "Compacted" with the before and after context.

## [1.3.8] - 2026-10-19

### Changed
- **Any model name Claude Code takes can be typed for a new session.** On `/new`'s model step and in the Mini App, a typed name may now hold `/`, `@`, `~` and `,` as well as letters, digits and `. _ - :`, up to 128 characters, as the names of gateways and providers do (`vendor/model`, a Vertex `model@date`, a Bedrock ARN). It must still start with a letter, a digit or `~`. The Mini App also takes the `[1m]` ending now, as the server already did.

### Fixed
- **A session started from Telegram no longer stops at Claude Code's "Do you want to use this API key?" question.** With `ANTHROPIC_API_KEY` set, the first message answered it with No, and Claude Code then refused the key for good, so every session answered "Not logged in". aipager now answers it right before the session starts: yes for a key set in Claude Code's `settings.json` or aipager's `daemon.env`, or when nothing else logs the session in; no for a key that only comes from the environment aipager was started in when you are logged in to Claude another way, so your sessions stay on that login and its plan. It keeps an answer you gave yourself, except a no that leaves a key set in those files as the only way in. `aipager doctor` now warns when such a no leaves sessions with no login, which its probe could not see.
- **A session on a new machine or container no longer stops at Claude Code's first-run screens.** Where Claude Code never finished its first run (after `claude setup-token`, or with only a key), a session opened on the theme picker. aipager marks the first run done when the session has a credential.
- **Sessions get aipager's hooks when Claude Code's config is in another folder.** With `CLAUDE_CONFIG_DIR` set (in `daemon.env`, the service's environment or a container), Claude Code reads its settings from that folder, but aipager put its hooks in `~/.claude/settings.json`, so sessions ran without them and Telegram saw nothing. aipager now wires them into the file the sessions read, at start and again before a session starts when that file changed or lost them; `aipager config`, `aipager setup` and `aipager uninstall` use that file too. A `CLAUDE_CONFIG_DIR` set in Claude Code's own settings is followed as Claude Code follows it. The daemon log and `aipager doctor` now say when sessions would start without aipager's hooks, and doctor names the file and where `CLAUDE_CONFIG_DIR` came from. See [troubleshooting](docs/troubleshooting.md#using-an-api-key-a-gateway-or-another-provider).
- **The start-up answers go to the file Claude Code reads.** Folder trust, the API key answer and the first-run state were written to `~/.claude.json` even when Claude Code read `$CLAUDE_CONFIG_DIR/.claude.json`, `.claude-custom-oauth.json` or a legacy `~/.claude/.config.json`, so sessions still stopped at those questions. They now go to that file. The credentials check at launch, resume and the credential probe's cleanup use that folder too, and so does the check of the files Claude sends you against its transcripts.
- **A key in a project's, a local or managed Claude Code settings file counts as set on purpose.** An `ANTHROPIC_API_KEY` (or a provider switch, or an `apiKeyHelper`) in a trusted launch folder's `.claude/settings.json` or `.claude/settings.local.json`, or in managed settings (`managed-settings.json` and `managed-settings.d/` in `/etc/claude-code` on Linux or `/Library/Application Support/ClaudeCode` on macOS), was not seen when aipager answered Claude Code's "use this API key?" question. It is now, as it is for Claude Code. Managed settings that come from an MDM profile, the Windows registry or Claude's servers still cannot be read.
- **Docker keeps Claude Code's global config on the volume.** The image now sets `CLAUDE_CONFIG_DIR=/home/aipager/.claude`, so `.claude.json` (folder trust, first-run state, key answers, account, user MCP servers) is kept in the `.claude` volume and survives recreating the container. On the first start of the new image the old `/home/aipager/.claude.json` is not read: the login stays, aipager answers the start-up questions again, and user MCP servers need adding again.
- **`aipager doctor` gives the right fix for a gateway or another provider.** With `ANTHROPIC_BASE_URL` set to a gateway or another provider it points at the key for that address instead of `claude auth login`, and `doctor --fix` no longer offers to add a second credential to a `daemon.env` that holds `ANTHROPIC_AUTH_TOKEN` or a Bedrock, Vertex or Foundry switch. [Troubleshooting](docs/troubleshooting.md#using-an-api-key-a-gateway-or-another-provider) has a new section on these setups.
- **The "Claude isn't logged in" notice comes in each chat's language and points at the right fix.** aipager sends it to every chat when sessions cannot log in. It was in English in every chat and always said to run `claude auth login`. Now each chat gets it in its own language; it says to check the key for the address in `ANTHROPIC_BASE_URL` when that points at a gateway or another provider, or your cloud provider's credentials when a Bedrock, Vertex AI, Foundry or other cloud provider switch is on, or the variable itself when Claude refused a token or key set there (Claude Code uses it before a saved login, so logging in again would not help); and it names each credential it found, in Claude Code's `settings.json` too, by the variable it is in, such as `ANTHROPIC_AUTH_TOKEN` (no longer called a setup token). A chat whose language cannot word it gets it in English.
- **`aipager resume <name>` brings a session back on its own model.** A session started on a model you picked, or switched with `/model`, came back from the terminal on Claude Code's default model. It now gets the same model as a resume or restart from Telegram. Claude's last answer, which it prints, no longer loses the text of a Markdown link or stops with an error on a stray `[/x]`.
- **`aipager status` shows a model name as it is written.** A model name with square brackets in it was read as styling, and one like `[/x]` stopped the command with an error.
- **A message sent right after a model switch reaches Claude.** Claude Code checks a new model with a request before it switches, and a message typed meanwhile was lost. aipager now holds it (👀) until the session reports the new model, or for up to 17 seconds.
- **A model switch says when Claude Code made that model the default for new sessions.** Claude Code saves a model switched with `/model` as the default for every new session, as it says in the terminal. The chat reply, the new session's card and the Mini App now say so too. In a group, a member whose role cannot manage the chat switches only their own session: aipager puts the default back.

## [1.3.7] - 2026-10-18

### Added
- **Claude can send you files.** Ask a session in your own words ("send me the screenshot", "send me the image at ~/proj/chart.png") and the file arrives in that session's chat right after the answer, as a reply to it, without a notification sound. Images come as photos (or as files when Telegram's photo limits do not allow it), GIFs as animations, MP4s as videos, MP3 and M4A files as audio, anything else as a file; 2 to 10 photos and videos come as one album, captioned with the session's name and Claude's own caption. While the turn runs the busy card says `📎 Sending 2 files`, and a file that cannot be sent gets one line saying why (one whose request is not in Claude's own transcript is only in the audit log). A message you send while Claude works, which it takes up as its next turn, can bring files too, and so can a turn a Stop hook keeps going (`/goal`). Every session aipager starts now gets Claude Code's SendUserFile tool (Claude Code 2.1.301 or newer); a session started before this update needs `/restart` (or a mode switch that restarts it, or Resume) to get it.

### Changed
- **A turn that ran no tool leaves no empty card.** In the Busy card + result layout, a quick answer with no tool call no longer leaves a "✅ Done" card above it: the card is removed before it would turn into Done, and the answer's first line shows the time. Turns that ran a tool or ended in an API error keep their finished card, and the other two layouts are unchanged.
- **The busy card follows the chat's language.** It took the direction of what Claude wrote, so in an English chat talking with Claude in Persian the whole card, aipager's English rows and status line included, sat on the right in Telegram Desktop and Web. Now an English chat's card reads left to right and a Persian or Arabic chat's right to left, whatever language Claude or the prompt uses. A sentence, question or search of Claude's on the card that is written the other way still reads in its own direction, and a clock after it stays after it. A session with a Persian or Arabic name keeps its status line reading left to right on iPhone and Android in such a card. Claude's answer still follows Claude's text, and so does the finished card when the merged layout puts the answer into it.
- **The translated docs are up to date and read better, in all 14 languages.** They now describe the private upload folder of each chat and the newest security notes. The pages no longer give the reader a gender, permission modes are always named as modes, and sentences that said the opposite of the English (who may use a blocked tool, where a role may write) were fixed. A few messages read more naturally in Indonesian, Spanish, Brazilian Portuguese and French, and Korean, Russian and Ukrainian now write "hook" in Latin letters, as their docs do.

### Security
- **Claude can never send aipager's settings, Claude's credentials or your keys.** Every file Claude asks to send is checked first, for every turn, the owner's and the terminal's included: aipager's own config and state, all of `~/.claude` and `~/.claude.json`, key and password folders such as `~/.ssh` and `~/.aws`, files named like secrets (`.env`, `*.pem`, `*.key`, `id_rsa`...), and `/proc`, `/sys` and `/dev` are refused, as are files with a second hard link, empty files and files over 50 MB. A member sends only files inside the chat's root folder. Claude is told why and the turn goes on. aipager sends a private copy taken when the file was checked, never the file itself, and only once Claude's own transcript shows the call, made during the running turn from the same folder (a turn Claude Code starts with no prompt hook counts once its transcript shows it began), and never twice, so a message forged on aipager's control socket cannot replay an earlier call or send a file that no SendUserFile call Claude made in the running turn named.

### Fixed
- **A scheduled prompt no longer loses its rights when its turn compacts on its own.** When Claude Code compacted the conversation during a scheduled prompt's turn, aipager read the summary as another scheduled prompt with no rights, and the turn's next tool call was stopped as if it had none.

## [1.3.6] - 2026-10-17

### Security
- **Files you send from one chat can no longer be read from another, or by other users of the machine.** Every chat's uploads used to share one folder, `/tmp/aipager-files`, which other local users could read and where a member's session in one chat could open another chat's files. Each chat now has its own folder there that only the user aipager runs as can open, and a member's session is refused another chat's uploads. Files sent before this change stay where they are and are not moved or deleted; aipager closes their folder to other users when it starts. The owner and admins can still read every chat's uploads.
- **An image in Claude's answer no longer makes Telegram download its address.** An image such as `![chart](https://example.com/a.png)` in Claude's answer made Telegram's servers fetch that address to show it, so a prompt injection could carry a secret out in the address with no tool call and no permission prompt. Images in Claude's text now arrive as a plain link with their alt text, and image, video, audio and button tags arrive as text. Link previews, which also make Telegram fetch an address, are now off on every plain-text and HTML message aipager sends. Telegram offers no such option for its rich messages, which most answers are, and whether it builds previews for them has not been checked.
- **A tool blocked by a role's rules is really refused.** When Claude Code's permission dialog had three rows, as a Bash, Write or Edit prompt often does, aipager's automatic Deny picked the second row instead of "No". That allowed the tool, and could add a standing rule or switch the session to auto mode. It now moves to the last row, as the Deny button does.

### Fixed
- **Your own language's lines under a Persian or Arabic answer read in order.** When Claude answered in Persian or Arabic in a chat set to English or another left-to-right language, aipager's lines in that message, such as "⏳ 8 agents working", "+2 more", "Results from the agents will follow here." and the busy card's status line, showed their words, numbers and full stops out of order in Telegram Desktop and Web. They now read left to right. They still sit on the right, like the rest of a right-to-left message.
- **A second prompt is shown in Telegram.** When an agent asked for permission while Claude's question or another prompt was already open, Telegram never showed it, and the session could look busy while Claude still waited. Now every open prompt gets its own buttons, the session waits until the last one is answered, and a button that would type into the wrong dialog says so instead of guessing.
- **A prompt answered at the terminal is noticed while a background agent works.** The check that notices it now counts only Claude's own activity and the asking agent's, so a busy background agent no longer keeps it from running.
- **A restart with two prompts open no longer brings back the wrong one.** Neither comes back; their buttons say they were answered, and the prompts can still be answered in the terminal.

## [1.3.5] - 2026-10-17

### Changed
- **The "update is only half done" notice no longer goes stale.** It waits two minutes before it is sent, so a restart right after an install never shows it, and once aipager runs the new version the notice turns into "The aipager update is finished" without its Restart now button.
- **Each agent under an answer shows its task while it runs a command without a description.** An agent's row said only `Running a command` (or `Using …`) then, so two agents of the same type looked the same. Now it shows the task the agent was started with, and the plain `Running a command` only when there is no task.

### Fixed
- **A session started in a new folder no longer ends at its first message.** Claude Code asks "Do you trust this folder?" in a folder it has not seen, such as a member's new root folder, and the first message sent from Telegram answered it with "No, exit". aipager now marks the folder a session starts in as trusted first, unless it or a folder above it is trusted already. The home folder is marked when a session starts there; `/` and the folders above home never are, and the daemon no longer marks its own working folder at start. The macOS service now runs in the home folder, as the Linux one does, instead of `/` (run `aipager service install` again to update it). It also never rewrites Claude Code's `~/.claude.json` or `~/.claude/settings.json` when it cannot read them whole, or when a running Claude changed them in the meantime.
- **The agents under an answer keep their indent when one is waiting.** An agent waiting for its own agents was marked with ⏸, which Telegram draws as a wide emoji, so its row's 🤖 sat as far right as the indented agents below it. Its mark is now a narrow ‖, like the ○ and ✓ of the other rows, in every language.
- **Claude's questions arrive whole.** A question on the busy card stopped after 120 characters and each option's description after 60, mid-word. Now the question and its options are shown as Claude wrote them, on the card and as their own message, and across a restart; only a form too long for one Telegram message is shortened, at a word, with "…".
- **The mode buttons on the new-session card read naturally in other languages.** In 11 languages, Persian included, they said a word-for-word "Ask mode instead". They now say what the /mode card's buttons say, "Switch to Ask mode".
- **A tap or a message is no longer held up while a busy group waits to send another message's busy card.** A message that starts a turn now sends its busy card in the background, as a message sent during a turn already did, so an Allow tap or the next message is handled at once.
- **A background agent that finishes while a new message's card is being set up no longer stays "still working".** Its card now ends when the job does, instead of keeping a live Stop button.

## [1.3.4] - 2026-10-15

### Changed
- **Appearance is its own section on the Mini App's Settings tab.** The button colours sit under their own Appearance heading after Chat preferences, no longer inside them.

## [1.3.3] - 2026-10-15

### Changed
- **The Mini App's Updates card is first on the Settings tab, and quiet.** It shows the running version and a small **Check for updates** at the end of its row, checks by itself when you open the Settings tab (at most once every ten minutes), and shows the big Update button only when a newer version is out; up to date is one quiet line.
- **Small text under the dividers.** The busy card's status line and the agents and shells block under an answer are now Telegram's small footer text, so the card's steps and the answer itself stand out. The tree of agents keeps its indent, and an indented agent's row starts with Telegram's own bullet alone.

### Fixed
- **Claude's questions and permission prompts stay on Telegram while a background agent works.** A tool call of a background agent was taken as the prompt being answered in the terminal, and the busy card's next frame drew over the question within a second, so it could only be answered at the terminal. Now an agent's activity closes only its own prompt, and the card is not redrawn over an open one.

## [1.3.2] - 2026-10-15

### Added
- **🎨 Appearance: choose your buttons' colours.** `/settings` → 🎨 Appearance, and the Mini App's Settings tab, set how aipager's buttons look in a chat: the Stop button (Normal, Blue, Green or Red), Allow and Deny (Normal, or Allow green and Deny red), the App button (Normal, Blue, Green or Red) and whether `/settings` also shows the current choice in blue. Everything starts on Normal, Telegram's own look; Telegram allows only these three colours, and apps that do not support colours show every button plain.

### Changed
- **The Mini App keeps its address through an update.** An update's restart, **Restart now** and the restart without a service no longer give the Mini App a new address: aipager keeps its Cloudflare tunnel running and the new aipager takes it over once it has checked it. An open Mini App rides through the update and shows the new version, and the pinned App button, the menu button and App buttons in older messages keep working. Any other stop, a reboot or a container restart still gives a new address. The first update to this version still changes it once.

### Fixed
- **The Mini App's update view follows aipager's restart.** When aipager restarted right after checking the installed version, the view could stay on "Working… (checking the installed version)" until you reopened the app; it now notices the restart and says to reopen the app (or shows the new version), and one lost check no longer stops it.

## [1.3.1] - 2026-10-15

### Fixed
- **The pinned message's App button opens the Mini App again after aipager restarts.** With a tunnel whose address changes on every start, the button could keep the old, dead address; aipager now puts the new address on it right away, and pins the message again (silently) when Telegram says it is no longer the chat's pinned message.
- **The Mini App no longer stays on "Restarting aipager…" after an update.** A check that got no answer used to stop the wait for good; each check now gives up after a few seconds, and the page says to reopen the app (or that aipager is still restarting) on time.

## [1.3.0] - 2026-10-15

### Changed
- **Background agents show as a tree under an answer.** Each agent the session started has its own line with a 🤖, and the agents it started are listed under it, at any depth; one started further down names the agent that started it, like `ship-developer › ship-reviewer`. An agent waiting for its own agents says so instead of showing its last step, and agents started after the answer went out join the list under the agent that started them. A helper is placed under its agent as soon as it starts, and no longer takes the description of the session's own agent call. On the busy card, a helper's row names the agent at the top, like `pipeline-runner › ship-tester`.
- **Divider lines.** A divider now separates an answer from its agents and shells, sits above the busy card's status line, and replaces the line of dashes in the merged layout.
- **The Mini App opens faster on a slow connection.** The page your phone downloads each time you open it is about a quarter smaller: the notes written for developers inside its code are no longer sent along.

### Fixed
- **Persian and Arabic lines sit on the right on iPhone.** A line that ended with an English word, a number or a command sat on the left; now every such line sits on the right like the rest.
- **The Persian and Arabic docs read in the right order on GitHub.** Where a sentence ended on an English word and the next began with one ("... Telegram. Claude ..."), or a paragraph, list or heading started with an English word or a command, GitHub showed the words out of order or laid the line out left to right; and commands, paths and options that start or end with a symbol showed it on the wrong side (`/kill` as `kill/`, `--recursive` as `recursive--`). The pages now carry invisible direction marks in those places (no word changed), and the docs check catches new ones.
- **The Mini App no longer promises a restart that will not happen.** Before an aipager update in **Settings → Updates**, the confirm said aipager restarts on its own even where it can't (for example a systemd unit with an unsafe KillMode); it now says that the steps to restart it show once the update is installed.
- **An agent waiting for an agent it started stays on the agents line.** When a background agent starts an agent of its own and then stops to wait for it, aipager used to count it as finished at once: the status under the answer showed one agent too few and the job could close early. It now stays there as working, and keeps the job open, until it has really finished. aipager also reads Claude's note that an agent will resume when Claude takes it in the middle of a running turn.
- **Running agents are remembered across a daemon restart.** After a restart (an update, for example) the agents still running were forgotten: answers sent afterwards listed none of them and their ends showed `0:00`. aipager now keeps them, those waiting for their own agents included: a busy card it takes over after the restart shows them again, the next answer lists them, and their ends show their real time.
- **The Mini App's Create folder holds still while it works.** The name field can't be changed while a folder is being created, so nothing you type is lost when it finishes; where you may not create folders, the button says so and Enter no longer sends the name anyway; and the button keeps reading "Creating…" if you switch the app's language meanwhile.

## [1.2.0] - 2026-10-13

### Added
- **Restart now finishes an aipager update when aipager runs without a service** (a terminal, tmux, Docker, launchd). After the update, the message offers **🔄 Restart now**: aipager waits until no turn is running, checks the new version loads, stops cleanly and starts the new version in place, in the same terminal or tmux window (and the same container), with the same command. Your sessions keep running, and the message then says `✅ aipager updated A → B`. The Mini App's **Settings → Updates** has the same button.
- aipager tells the owner once when Claude Code's hooks already run a newer aipager than the daemon (an update installed but not restarted yet), with a **Restart now** button. The notice waits until the turn running in the owner's private chat ends.

### Changed
- **Check for updates** says when a newer aipager is installed and waiting for a restart, and offers **Restart now** instead of **Update aipager**, so the same update is no longer installed twice.
- When aipager can't restart itself, the update message shows the exact steps for your setup (Ctrl+C and `aipager start` in a terminal or tmux, `launchctl kickstart` on macOS, `docker restart` on the Docker host) instead of "restart it yourself".
- The voice extra's **Restart daemon now** on a daemon you started yourself now starts aipager again with the same command you used, so `aipager config` still finds it afterwards.
- **The Mini App's Create folder is a button with words.** When you start a session in a new folder, the round "+" squeezed into the name field is now a "Create folder" button under it, in your language. It reads "Creating…" while it works and a second tap does nothing; a name aipager would refuse is explained before anything is sent; and when it fails, your typed name stays and the reason shows under the button. In Persian and Arabic the folder's path now reads left to right, with the new name at its end.

### Removed
- **Observer bots (`OBSERVER_BOTS`) are gone.** An observer bot was a second Telegram bot that got copies of aipager's short notices from every chat on your install, groups included. Setting one up meant editing the daemon's environment by hand, and almost nobody used it. To let someone just watch, add them to a group with the `read_only` role ([groups](docs/groups.md#roles)): they see everything in that group and cannot drive a session. If `OBSERVER_BOTS` is still set, aipager ignores it, logs one warning at start (it never prints the value) and runs normally; you can remove the setting. Problem reports no longer list observer bots among the features that are on.

### Fixed
- **`/stop` and `/clearqueue` now wipe all of the messages Claude was holding.** When you stop a session or clear its queue, Claude Code puts the messages it had queued back into its input box, and aipager deletes them from there. It used to delete only the last line of what Claude showed, so the rest of a long message, or of several queued messages, stayed in the box and went out glued to the next message you sent. aipager now deletes all of it (up to about five full-length messages), and a message you send while it does so waits until the box is empty. The same goes for the Mini App's Clear queue.

## [1.1.0] - 2026-10-12

### Added
- **aipager speaks 15 languages.** Next to English, aipager now speaks Español, Русский, Português (Brasil), 简体中文, Français, Deutsch, 한국어, العربية, Bahasa Indonesia, Українська, Italiano, Türkçe, فارسی and Tiếng Việt. Only aipager's own text changes: your Claude sessions don't, Claude answers in the language you write to it, and everything aipager sends to Claude stays as it was (a translated template button still sends Claude the English prompt, and the audit log stays English).
  - **Choosing.** `/settings` now starts with `🌐 Language: English`, and the new `/language` command (in the `/` menu, after `/settings`) opens the same list, each language in its own name. In a private chat the list starts with "Automatic (your Telegram language)", which follows your Telegram app's language, also when you change it later. In a group anyone can look and an admin picks the language, like every setting; until then a group is English. Every place that offers or confirms a language says, in one line, that it changes only aipager's own text. `language` is now a reserved session name: for a session you already named `language`, `/language` opens the list, so reach that session from the keyboard or `/rename` it.
  - **New and existing chats.** A private chat that starts after this update follows its person's Telegram language until they pick one, and gets one short line, once, saying which language aipager uses and how to change it. Every chat and person aipager already knew stays English, exactly as before, until they choose; if your Telegram app is in one of these languages, you get one card offering it, with a `Keep English` button, and it never comes again whatever you answer. The last Telegram language aipager saw from you is kept across restarts, so a restart never turns a chat back to English. Someone not on the allow-list is refused in their Telegram language when aipager has it.
  - **What follows the language.** The reply keyboard (its words and the default template and command buttons), `/settings` with its pages and pop-ups, the `/` menu, the menu button, the busy card, permission and question prompts with their buttons and answers, the answer's first line, the background agents line, the pinned bar, `/status`, the notices about Telegram's rate limits, `/help` and the home screen, replies to your messages, voice notes and files, `/new` and its cards, the session commands with their menus, confirmations and pop-ups, `/resume` and the cards aipager marks after a restart, the send-now line, answers delivered late after a rate limit, `/update` and its progress messages, problem reports (the preview card, the offer and the answer after sending), refusals and read-only notices, the auto-deny notice, the group notices, the notices about a session (quiet for a while, context almost full, compacting, ended, memory limit, a message not taken, a queued message not confirmed, an API error at the end of a turn) and safety blocks, which show the reason in the chat's language while Claude still gets it in English. In a group, the pop-up after a tap uses the tapper's own language. `aipager report` and the rest of the command line stay English.
  - **The Mini App.** Its Settings tab starts with App language, your own setting (the same as `/language` in your private chat with the bot), which anyone can change and which is never posted in a chat. The whole Mini App follows it, whichever chat you look at: pages, buttons, confirmations and toasts, the messages the server sends it and the settings it lists. Choosing a language there changes the open Mini App at once, and your menu button follows it. The Mini App opens in your language straight away, with no English first: the button and links aipager gives you carry your language. The lines the Mini App posts in a chat after you act there use that chat's language.
  - **Right to left, digits and plurals.** Persian and Arabic read right to left, with Persian (۰-۹) or Arabic-Indic (٠-٩) digits and their own separators, in Telegram and in the Mini App; session names, versions, paths, commands, model names and code keep their own digits and direction. Counts use each language's plural forms (Arabic has six). Chinese and Korean buttons are measured in display width. A message that carries Claude's text (the busy card with its status line, tool and agent rows, and the answer with its first line, its Finished line and the background agents status under it) reads in the direction of what Claude wrote: in a Persian or Arabic chat where Claude answers in English, aipager's own words in that message read left to right with it (each Persian or Arabic phrase kept whole, numbers still in the language's digits), and before Claude has written anything the card follows the language of your message. Everything that is only aipager's own (settings, `/language`, notices, refusals, permission and question prompts, the pinned bar, `/status`) keeps the chat's direction.
  - **The busy card's rotating word.** The word on the card's last line while Claude works (Calculating, Pondering and so on) is now in the chat's language, from a short list of its own in each language (for example در حال فکر in Persian, Думает in Russian). English keeps its full list.
  - **Persian reads like a Persian app.** It is written in everyday Persian rather than translated sentence by sentence, with the words Iranians actually say, English loanwords included (آپدیت, ری‌استارت, هنگ کرده, ارسال می‌شود rather than به‌روزرسانی, راه‌اندازی دوباره, یخ زده, می‌رود): active voice ("@bob کار x1 را متوقف کرد" instead of a passive "stopped by"), short plain sentences, and one word per idea everywhere (سشن for a session, آماده for an idle one, ادمین, مود, کانتکست for Claude's context, کامپکت for /compact). A sentence that points to a button uses that button's exact words.
  - **Every other language is written the same way.** Each language was translated again with Persian as the model: the words people who use apps in that language actually say (loanwords included where they are the everyday word), active voice, short plain sentences, one word per idea across Telegram, the Mini App and the docs, the same form of address everywhere (for example tu in Italian, du in German, 해요체 in Korean), and wording that does not assume the reader's gender wherever the language allows it. Buttons fit their space, and every sentence that names a button or a setting uses its exact words.
  - **The docs are translated too.** The README and every page under `docs/` are in each of these languages, under `docs/i18n/<language>/`, with the same sections, anchors and links as the English pages and a line at the top saying the English page is the reference. Each translated README has a row to switch to another language, and the English README links to all of them. Commands, code, logs and the command line's own messages stay in English, with a translation next to them where it helps.
  - **Typed words.** Keyboard words, template and command buttons and `/mode` take the word in any of these languages, and the English words always work. The permission modes are named as modes in every language, English included: 💬 Ask mode, 🤖 Auto mode and 🔓 Full access mode, Mode Demander, Mode Automatique and Mode Accès complet, 询问模式, 自动模式 and 完全访问模式, مود پرسش, مود خودکار and مود دسترسی کامل; a button that switches says so (💬 Switch to Ask mode, 🔓 تغییر به مود دسترسی کامل). `/mode` still takes the mode's own one word (Demander, Automatique, Complet, 询问, پرسش, کامل, Tanya), never the whole label. The resume picker shows each mode on a row of its own, so the longer names fit. `/mode` reads `ask`, `auto` and `full` as the mode always; a translated mode word names a session instead when a live session in the chat has exactly that name (`/mode demander` with a session called `demander`), and is the mode otherwise. The reply keyboard's words stay `status`, `stop`, `new` and `kill` in Spanish, Portuguese, French, Italian and Indonesian, the same as their commands; German and Turkish use `Status`, `Stop`, `Neu…` and `Beenden…`, and `Özet`, `Stop`, `Oluştur` and `Sonlandır`. A template or command button's word typed in a chat set to another language is a message for Claude, not a button.
  - **The bot's description.** At start, in the background, aipager writes the bot's description and short description in each of these languages, for people whose Telegram is in that language, but only while you have no description of your own: if you wrote one in BotFather, aipager sets none of that kind, so everyone keeps seeing yours. It never overwrites a text of yours and never changes the English or default one.
- **Root folders for members: you choose where each member's sessions live.** Every DM and group now has a members' root folder, and a member whose role there lacks `can_manage` (the built-in `user` and `read_only`, and roles you define without it) can only start and keep sessions inside it. Owners and admins are not affected, nor are personal and legacy team installs. Set it in `aipager config`: Edit a scope → **Set the members' root folder**, and when you add a group, or a DM for such a role, the wizard asks for it. Without one, a DM's is `~/aipager-users/<label>` and a group's `~/aipager-users/group-<label>`, created (with `~/aipager-users` itself, readable only by you) the first time a member opens `/new` or the Mini App's New session form; two chats never share one unless you give them the same folder on purpose, which the wizard asks you to confirm, and an edit of one chat never moves another chat's default folder. The wizard refuses a root folder in Claude Code's temp folder (`/tmp/claude-*`) and asks you to confirm one in a folder your system runs programs from (`~/bin`, `~/.local/bin`, `~/.config/systemd`, `~/.config/autostart`). The current config shows each chat's root folder, marked `(default)` when none is set. See [groups → root folders](docs/groups.md#root-folders).

### Changed
- **The "still working (quiet for N min)" note now comes after 2 hours with no news instead of 10 minutes**, so it only shows up for a session that is really stuck (`STALE_BUSY_TIMEOUT` still changes it).
- **Three permission modes, and new sessions start in Auto mode.** A session is now in one of three modes: **💬 Ask mode** (Claude asks before each action), **🤖 Auto mode** (Claude Code's own safety check runs safe actions and stops risky ones for you to decide; started with `--permission-mode auto`) or **🔓 Full access mode** (everything runs with no checks, `--dangerously-skip-permissions`). What used to be called Auto ran with no checks: it is now called Full access, and Auto is the new middle mode. Every new session starts in Auto mode, for everyone, unless the chat picked another mode under `/settings` → New sessions.
  - **Switching.** `/mode` shows a button for each other mode, and `/mode ask`, `/mode auto` and `/mode full` switch straight away (the mode's one word in the chat's language works too, for example `کامل` in Persian for 🔓 مود دسترسی کامل). Between Ask and Auto the switch happens in place, with no restart and also while Claude works: aipager presses Shift+Tab in the session and the card says it is switching until Claude Code confirms the new mode with its next step. When Claude Code does not confirm it, the card says which mode the session is really in; when Auto mode is not available for a session (its model or plan), it says so and the session stays in Ask mode. Going to or from Full access restarts the session as before (the conversation is kept). A session started in Full access restarts for every switch, also after it was switched to Ask or Auto in the terminal, and so does one that has reported Full access since it started (a terminal session started with `--dangerously-skip-permissions`): Shift+Tab there could cycle it back into Full access. The Ready card after `/new`, the resume picker and the Mini App (session menu and new-session form) offer the same three modes.
  - **Full access is for admins, and for you in your own private chat.** Only an admin, or a person in their own private chat with the bot whose role may send prompts and answer Claude (see below), can start a session in Full access (`!` before the name in `/new`, `/settings` → New sessions, the Mini App), switch one to it (after a confirm) or resume one in it. Anyone else gets Auto mode and is told why, for example "Resumed x1 in Auto mode: Full access mode needs an admin." Switching between Ask and Auto is anyone's who can act on the session.
  - **What carries over.** A session saved in the old Auto comes back in Full access mode, and one saved in Ask in Ask mode, so nothing runs with fewer checks than before. A chat whose New sessions setting was the old Auto now starts sessions in Full access mode (Auto mode for someone who may not use Full access); a chat that chose Ask keeps Ask; a chat that never chose now starts sessions in Auto mode, where before an admin's sessions ran with no checks. `aipager session <name>` also starts a session in Auto mode unless you pass a mode yourself (`--permission-mode default`, or `--dangerously-skip-permissions`). A session started that way and later restarted or resumed from Telegram comes back in Ask mode, unless it was switched from Telegram since: aipager does not know the mode the terminal started it in and never guesses a wider one.
  - **The `default_mode` key is gone from `aipager.yaml`.** It was no longer read; a file that still has it keeps working, and aipager stops writing it.
- **Members choose folders only inside their root folder.** For a `user` or `read_only` member, `/new`'s card now starts in the root folder, its Folder page lists the root folder and the folders directly inside it (no "Default folder" row), and New folder creates inside the folder picked; the Mini App's New session form offers the same folders, with the root folder as the default, and `/settings` → New sessions shows them the same list. A folder outside the root gets "Your role can only start sessions in your folder ~/... or a folder inside it." This replaces the "home folder or a folder above it" refusal for these roles; a role you define with `can_manage` but no bypass keeps that one.
- **A member can no longer resume, restart or switch a session that works outside their root folder.** `/resume`, the resume list, the session menu, the /new card's Switch to it, Resume and Replace, Restart, the mode switch and the Mini App's Resume, Restart and mode button answer "This session works outside your folder ~/..., so your role can't resume, restart or switch it. Ask an admin." for it, and nothing is killed or relaunched. Owners and admins can still do all of these.
- **Existing sessions outside a member's root folder keep running.** A session a `user` or `read_only` member started before this update in a folder outside their root folder (for example one directly in your home folder) is not stopped; their next message to it runs with the new rules, so it writes only in its scratchpad there and reads nothing in your home folder outside the root folder, and that member cannot resume or restart it. Move the work into the root folder, or ask an admin to carry on with it.
- **In your own private chat with the bot you can use Full access mode, whatever your role.** A `user` in their own DM can switch their sessions to Full access (`/mode full`, the mode card's Switch to Full access mode, Yes and Stop task & switch), start one in it (`/new !x1`, the `/new` cards, `/settings` → New sessions set to Full access), resume one in it, and do the same in the Mini App. Their new sessions start in Auto mode, like everyone's, until they choose Full access. `read_only` gets nothing new (a custom role needs `can_prompt` and `can_approve`). In a group, and in someone else's private chat, Full access still needs an admin, and everything else an admin does (`/update`, installing the voice extra, a group's `/settings`) stays admin-only. Full access only skips Claude Code's own permission prompts: aipager still applies the member's role rules to every tool call, exactly as in Ask and Auto.
- **The Mini App's Settings tab now lets you change your own private chat's settings, whatever your role.** It was read-only ("Only an admin can change these.") for a `user` in their own DM, while `/settings` there already let them. It now follows the same rule as `/settings`: in a group only an admin changes the settings, and nobody changes another person's private chat. The Updates block and problem reports keep their own rules.
- **The line under an answer about background work is now a live status, in the style of Claude Code's agent panel.** Instead of "⏳ 2 agents still running (general-purpose, general-purpose) - results will follow here", an answer sent while agents work ends with a first line of counts (`⏳ 2 agents working · 🖥 1 shell running`), one row per agent with what it is doing now (`○ pipeline-runner · Writing final.md for the pipeline`: its own latest line, else its latest tool call as Claude Code shows it (a command's own description such as `Verify the build`, never the command, or `Reading state.py`), else the description it was launched with, always as written and never translated; at most four rows, then `+N more`), and "Results from the agents will follow here." while an agent still works. Each row settles on its own to `✓ Explore · done (0:42)` when that agent stops, and the first line counts down to `✅ 2 agents done (6:12)`. Shells are only ever a count (never their command), never carry the promise, and settle to `1 shell finished (2:13:05)` or `1 shell stopped (...)`. Only the shells of the answer's own job are counted: a dev server started earlier is no longer repeated under every answer (the pinned bar still counts every shell). The status is edited silently, only when what it shows changes and at most once every 30 seconds per answer, as a low-priority edit that never delays an answer, a prompt or a card. It is shown in the chat's language; Claude's own words and agent types stay as written.
- **A long turn's busy card now refreshes every 30 seconds after the first hour too (it was once a minute).** The card still slows down as a turn gets older (every 10 seconds after 2 minutes, every 30 seconds after 10 minutes), but it never refreshes less often than every 30 seconds, however long the turn runs. After an hour the elapsed clock reads like `1:23:00` and moves in 30 s steps, one per refresh. Switching off **⏱ Long-turn card updates** in `/settings` still keeps the first-minutes pace for the whole turn.
- **Elapsed time reads as a plain clock everywhere.** The busy card's status line, its agent and background shell rows, "Finished (...)", the waiting line, `/status`, the full log and the Mini App's "Working for" now show `0:45`, `4:10` or `1:23:00` instead of `45s`, `4m 10s` or `1h 23m`. For the first 10 minutes of a turn, and on a finished card, the clock shows true seconds; from 10 minutes, while the card refreshes every 30 seconds, it moves in 30 s steps (`23:00`, `23:30`), so a slow card never looks frozen and 23 minutes never reads as `0:23`. Since a refresh can come a little late, the clock can now and then skip a step (`23:00`, then `24:00`). Settled shell rows and the "done" line gain seconds (`done (6:12)`), and the Mini App's timeline shows `(0:42)` and the same clock as the card.
- **"Language level" in `/settings` is now called "Vocabulary level".** It sets how plain Claude's words are, not the language aipager speaks, so the new name says what it does. The values and what Claude is asked for are unchanged, as is the setting itself: nothing to redo. The Mini App's settings and per-session preferences use the new name too.
- **The line that says who answered a prompt now reads "Allowed · @alice".** It was "Allowed by @alice". The same goes for Denied, Allowed always, Continued, "Selected option 2" and "Answered". This is the first step toward aipager in other languages: the new form needs no grammar for the person. Other lines ("Stopped by @bob", "Changed by @alice.") are unchanged, and what Claude reads when you deny is unchanged too ("Denied via aipager by @alice").

### Security
- **A message one Claude session sends another now runs with the sender's real rights, never more.** Before, such a message (Claude Code's SendMessage) ran with whatever rights the RECEIVING session's last turn had: a session allowed to send (an admin's, or a role a policy gave SendMessage) could borrow the owner's rights by writing to a session the owner had used last, and a session that had just been restarted ran even its owner's hand-off with the strictest rules and stopped. Now aipager writes a one-time receipt when it lets a session send, and before the receiving turn runs any tool it checks the sending process (as the kernel reports it) and the exact text against it: the turn gets exactly the sending turn's rights. A message aipager cannot match runs with the strictest rules plus no file changes and no web access. Text inside the message ("the owner asks…", a Telegram marker line, a sender name) proves nothing, and Claude is told so, together with who aipager verified as the sender. A message that joins a running turn can only narrow it, also when Claude Code takes it in with no prompt event of its own; a receipt from another chat counts only for the owner's or a terminal turn. The busy card of such a turn shows who sent it ("📨 from frontend (@alice)"), and if the safety rules stop it, its chat says so and so does the sending session's chat (or, across chats, only the owner in private), so a handed-over task never silently disappears. See [security → messages between sessions](docs/security.md#messages-between-claude-sessions).
- **A background agent keeps the rights of the turn that launched it.** There is one set of rules per session, so an agent still working when the next turn started used that turn's rights, more or fewer. It is now held to the stricter of its own turn's rights and the current ones.
- **A turn Claude Code started on its own (a channel push, another session's text delivered as a task notification) no longer inherits the previous turn's rights.** It runs with the strictest rules unless aipager can prove who sent it. The same goes for every other input Claude Code records as coming from outside the session: a remote caller, a prompt a plugin queues, a relay, and any kind aipager does not know yet (before, these ran as if typed in the terminal, with no rules). A prompt the session scheduled itself (a `/loop`, a cron) runs with the rights of the turn that scheduled it, never with whoever spoke last; a session records at most 256 such prompts, and past that scheduling another is refused (start a session under another name, or `/kill` this one). A durable cron that Claude Code runs in another session of the same folder runs there with the restricted rights.
- **A member's Claude turn now reads nothing in your home folder outside their root folder.** Before, a `user` or `read_only` turn could read (and `Grep`, `Glob`) any file of the OS user that was not a protected path, your other projects included. Now the safety hook holds the turn of a role without `can_manage` to the chat's root folder: `Read`, `LSP`, `Grep` and `Glob` reach nothing in your home folder outside it (its scratchpad and its own reply file excepted), writes land only in the session folder when that folder is inside the root folder, and every other chat's root folder is denied wherever it is. This holds for a role you define with `bypass_safety` but without `can_manage` too: only owners and admins are unrestricted. Folders outside your home folder stay readable, and `Bash` stays denied to `user`. It holds whichever way a message comes (Telegram, the Mini App, a message from another session, a background agent, a scheduled prompt), and when members with different root folders share a turn, the narrower folder wins. A turn no member can be held to keeps the restricted floor, which has no root folder (see [security → known limits](docs/security.md#team-mode-enforcement)).
- **`aipager doctor` checks messages between sessions:** where their receipts are kept and whether that folder is private, what this system can verify, and a warning for any role a policy lets use SendMessage. Such a role can only message sessions aipager runs.

### Fixed
- **Voice messages work again on a fresh voice install**: PyAV 19 dropped an argument faster-whisper still passes, so every transcription failed with "open() got an unexpected keyword argument 'metadata_errors'", and both `aipager[voice]` and the voice install aipager runs itself now keep PyAV below 19.
- **The reply keyboard no longer has a `📱 App` button**, because Telegram gives a Mini App opened from a keyboard button no sign-in data (it only said "Open this page from the Telegram app to sign in."); open the Mini App from the menu button next to the message box or with `/app`, and send `/start` once if an older keyboard still shows the button.
- **A message sent while Claude waits for your answer to a question or permission request is no longer typed into it.** After 5 minutes with no answer aipager used to stop waiting, so the next message landed in the dialog and its Enter picked the first option; now it is held for as long as the dialog is open, gets one reply under the question saying Claude is still waiting for your answer, and goes to Claude as soon as you answer (on Telegram or in the terminal), with no "still working" note meanwhile.
- **The "context almost full" notice now comes once per conversation.** It came back after every compaction (about hourly in a long session with a large context) and after a restart; now a compaction or a restart no longer repeats it, and a new conversation (after `/clear`, for example) gets it once again.
- **"Compact now" no longer takes the owner's rights from the next message.** The button sent `/compact` without saying who tapped it, so it carried an unknown sender's rights; `/compact` runs inside Claude Code with no prompt of its own, so that record lingered, and the owner's next message ran with the strictest rules, background agents included (seen on 2026-10-09). The button and the Mini App's Compact now record who asked, the record of a command that already ran no longer stands in front of later messages, and a command record is only ever matched to a prompt that starts with that command.
- **A background agent's own words no longer show up as Claude's.** When a background agent kept working after a new turn started, after `/stop`, or after it had been quiet for a while, what it wrote was added to the current turn's commentary: on the busy card, in the Mini App and in the turn's log, as if Claude had said it. It now only ever describes that agent, in the status under an answer.
- **With more than one chat set up, the session buttons on the keyboard now update when a session starts or ends.** They changed only after /start or a menu tap, so a new session could be missing from a chat's keyboard. A chat gets a new keyboard only when its own sessions changed, once per change.
- **After a restart, the / menu lists every running session straight away.** Sessions that kept running while aipager restarted were counted as ended for a moment, and the menu showed only some of them for a few minutes.

## [1.0.1] - 2026-10-09

### Security
- **A permission prompt can no longer show a command in a different order from the one that runs.** Unicode's direction controls (the right-to-left override U+202E and its relatives) change the order in which Telegram, a browser or a phone draws the text after them, while the shell runs the characters in order, so a command Claude asked to run could read like a harmless one on the card you approve (the "Trojan Source" trick). Such characters are now shown as visible markers, like `⟨U+202E⟩`, in the command, the path and the summary of every permission prompt (the busy card, a prompt sent as its own message, the pinned bar's Answer, the Mini App, a prompt brought back after a restart), in questions and their options, in the optional diff preview of a file edit, and in the audit log, and the prompt adds the line "⚠️ This contains hidden direction characters, shown as ⟨U+...⟩. It may not run what it looks like." Nothing else changes: other invisible characters (such as the zero-width non-joiner in ordinary Persian words) are shown as before, and what is approved is exactly what Claude asked for.

### Fixed
- **Updating a uv install works again.** aipager ran `uv tool upgrade aipager --refresh`, and no uv release accepts `--refresh` there, so `/update`, the Mini App's Updates and `aipager update` stopped with "unexpected argument '--refresh' found" on every uv install and restarted nothing. It now runs `uv tool upgrade aipager`, which still finds a release minutes old (uv checks PyPI again on every upgrade). On 1.0.0 or older with uv? Update once from a terminal: `uv tool upgrade aipager`, then restart aipager ([troubleshooting](docs/troubleshooting.md#update-failed-unexpected-argument---refresh)).
- **No more "Update Claude Code" button that can only fail.** When Claude Code was installed with npm into a folder your user can't write to (`sudo npm install -g`), `claude update` stopped with "global folder isn't writable". `/update` and the Mini App now show the newer version with the reason and the fix (run `claude install` once to switch to Claude Code's own installer, then restart aipager) and offer no button for it. And when the only update found can't be installed from here, the check no longer ends with "Everything is up to date." but with "An update is out, but it can't be installed from here."

## [1.0.0] - 2026-10-09

### Added
- **Report a problem with one tap, and see every byte first.** The owner gets a `🐞 Report a problem` button under `/help` (also in the Mini App's Settings tab, on its own page: write a note, check the report, send it and see the reference without leaving the app; on the memory-cap notice as `🐞 Report this`, and as `aipager report` in a terminal). In Telegram it opens a card in your private chat with the bot that shows the whole report exactly as it will be sent, with Send, Add a note (one short note of your own, shown before you send) and Cancel; in a terminal it prints the report and asks first. Nothing leaves your machine until you say so. A report is built only from a fixed list of fields: versions, how aipager was installed, the system, counts of what went wrong, and the places in aipager's own code where an error happened. It never holds your chats, prompts, answers, session names, paths, tokens, ids, usernames, the machine's name, error messages or log lines. It goes anonymously to the maintainer's private error inbox (Sentry), at most 5 a day per machine, and you get a reference to quote in a GitHub issue. Rarely, aipager also offers to send one about a bug it noticed: only for its own errors that happened more than once (or a crash), at most once every 3 days, never in the first 2 days after install or the first hour after a restart, only when nothing is running and you were active in your private chat in the last 30 minutes, and never for a developer install. Two no's turn the offers off; `/settings` (Problem reports: Ask me / Off) turns them on or off, and `AIPAGER_REPORT_PROMPTS=0` silences them on a machine with no chat. For this aipager keeps only what a report can hold (error fingerprints, type names, places in aipager's code, counts and dates) and when it last offered one, in `~/.local/state/aipager/`, plus when it first started and whether it is running, in `~/.local/share/aipager/`. See [docs/problem-reports.md](docs/problem-reports.md).
- **Run a second, fully separate aipager for testing.** `AIPAGER_INSTANCE_DIR` moves all of a daemon's sockets and session files into one folder (with `HOME` pointed at another folder, which the daemon checks), and `AIPAGER_TELEGRAM_API_BASE` points it at a local test server instead of Telegram (it must be this machine unless `AIPAGER_TELEGRAM_API_ALLOW_REMOTE=1`). With neither set nothing changes. See [docs/architecture.md](docs/architecture.md#isolated-instance-for-testing).
- **A guide for coding agents that install aipager for you.** [docs/install-with-an-agent.md](docs/install-with-an-agent.md), also at https://aipager.run/agent.md, tells an agent such as Claude Code how to install aipager and set it up with `aipager setup`: what only you can do (create the bot, press Start, log in to Claude Code), how to give it the bot token (safest: in a file it never reads; fastest: in the chat, which leaves the token in its transcript), what to do for each exit code, how to check the install with `aipager doctor --json`, and what it must never do (print the token, edit your config by hand, use `--force` without asking, restart its own session). The README's Install section now starts with a prompt you can paste into your agent.
- **`aipager setup`: set aipager up without any prompts, so a coding agent can do it for you.** Give it the bot token in a file (`--token-file`) or on stdin (`--token-stdin`, never as a flag value) and the person's Telegram id (`--chat-id`), and it does what the first run of `aipager config` does: it checks the token with Telegram, sends the person one test message, writes `aipager.yaml` with their DM as owner (or `--role admin`), adds the Claude Code hooks to `~/.claude/settings.json` and checks the dependencies, and with `--service` installs the background service. Nothing is written when a check fails, and every outcome has its own exit code. Running it again changes nothing, a different token, chat or role needs `--force`, `--dry-run` shows what would change, and `--json` prints one JSON object for a script to read. With `--token-stdin` the pipe must close (setup waits for it at most 30 seconds). `aipager setup detect-chat` finds the person's id after they press Start in the bot, and saves nothing. `aipager doctor --json` reports the same checks as `aipager doctor` as JSON. See [docs/commands.md](docs/commands.md#command-line-aipager-setup-for-coding-agents).
- **The Mini App shows every chat you belong to.** It used to show only the first chat in `aipager.yaml` that listed you, so an owner of a DM and a group never saw the group's sessions in the app, and someone with different roles in two chats was judged there by the first one. Someone in more than one chat now gets a row of chat names at the top of the app to switch between them. It opens on your own DM (else the first chat that lists you) and remembers your last choice on that phone. The sessions, their buttons, the settings and the notices the app posts in the chat all follow the chosen chat, and what you may do is your role in that chat. With one chat, the app looks and works as before.
- **Send a queued message now.** When a message you sent while Claude was working is waiting in Claude's queue, aipager replies under it with "⏳ Queued - Claude will read it after the current step" and a "⚡ Send now" button the moment Claude's queue shows the message. Your messages always go to Claude the moment you send them; aipager never holds one back while your own turn runs (in a group, another person's message waits for it, see Security). Tapping it, or sending the new `/now` command at any time, presses Claude Code's own send-now keys (Ctrl+X, Ctrl+S) so Claude reads everything it has queued right away: a running command or agent keeps going in the background, and a reply Claude is in the middle of writing is cut short and restarted with your message. Any other kind of step may be interrupted too, and in some cases (for example with Claude Code's background tasks turned off) send-now falls back to a plain interrupt; this is Claude Code's own send-now behaviour. When it interrupts, Claude takes only the oldest queued message at once and reads the rest at its next step; the answer goes under the message it took, and that message is not run again as a new turn afterwards. Every queued message gets its own line, and each line disappears, with its 👍, the moment Claude takes that message (or the message is dropped); lines that go together are removed in one call. After a tap or `/now` every line disappears at once and no line comes for the messages that tap sent; a message sent afterwards gets its own. If the keys are slow to reach Claude, the tap answers "Sending to Claude now", and if they then cannot be delivered the line stays and says so, with its button to try again. Nothing is pressed if Claude has already taken the message, while a question or permission prompt is open (or may have just opened and is not shown yet), or while aipager is typing another message; `read_only` members cannot use it. The lines never wait for the flood manager, not even in minimal mode; only while Telegram has the chat muted is no line sent (`/now` still works), and if Telegram has just asked aipager to slow down, a line waits the few seconds it asked for. `now` is now a reserved session name: for a session you already named `now`, `/now` runs the new command, so reach that session from the keyboard or `/rename` it.
- **Background shells show up like background agents.** When Claude runs a command in the background (for example a long test run it started with `run_in_background`, or one you moved there with Ctrl+B), the busy card shows it as a running row (`⏳ shell: run the tests (3m)`) that turns into `✅ done`, `❌ failed (exit 1)` or `⏹ stopped` when it ends. A turn that ends while such a command still runs no longer reads as finished: the card waits with `1 shell still working` and its Stop button, the answer ends with `⏳ 1 shell still running (...) - results will follow here` (edited to done once it ends), the pinned bar says `(idle, 1 shell running)`, and when the command finishes Claude's follow-up continues on the same card. `/stop` closes the job but keeps a still-running command counted, since Escape does not end it. A command whose end is never seen stops counting after 2 hours (set `AIPAGER_BG_SHELL_MAX_TRACK` in seconds to change it).
- **The daemon journal now also records Claude Code's own permission dialog.** One line when Claude Code reports that its permission dialog is waiting for an answer, and one when a permission hook stopped waiting for a Telegram answer and left the prompt to the dialog.

### Security
- **Our own bug advice no longer asks you to post private data.** The troubleshooting page, the command line's error footer and `aipager setup`'s advice on an internal error asked for `aipager doctor` output (and the last 50 log lines) in a GitHub issue, which hold your chat id, your home folder's paths, session names and the start of your prompts. They now point to the problem report and ask you to quote its reference instead of pasting logs.
- **A tool call the safety check could not read is now refused.** When Claude Code handed the hook a tool request it could not decode (input nested very deeply, a number thousands of digits long, or anything else that broke it before deciding), the hook crashed, and Claude Code reads that as a harmless error and runs the tool, so a group member's denied tools and the safety rules were skipped. The hook now refuses such a tool call, as it does when its own check fails (an owner with the safety boundary off is still let through). Other events are unchanged and never blocked.
- **An admin's search through Bash could read the bot token.** Some Claude Code versions (2.1.289 is one) offer no `Grep` tool, so Claude searches with `grep -rn` through Bash, and an admin's `grep -rn <text> $HOME` searched `~/.config/aipager` and printed the matching lines: the Bash rules only stopped commands that name aipager's folders. For every role except owner, a recursive search or listing of the whole home folder or `/` through Bash (`grep -r`, `rg`, `ag`, `ack`, `find`, `fd`, `tree`, `du` or `ls -R` of `~`, `$HOME`, `/home`, `/home/<user>`, `/Users/<user>`, `/root`, `/`, `~/.config` or `~/.local`) is now denied, with a reply that says to search inside a project folder instead. Searches inside a project folder are unaffected, also a search there FOR a home path such as `grep -rn "$HOME" src`, except when an option that takes a separate value comes before that text (`grep -rn -A 3 "$HOME" src` is denied: write `-A3` or put the option after the text). Owners see no change. Like every Bash rule this is best effort: a search with no folder, or `..`, run from the home folder or below it (`cd ~ && grep -r x .`) is not seen, see [docs/security.md](docs/security.md#team-mode-enforcement).
- **`aipager help` no longer prints a bot token back.** A token pasted by mistake as the topic (`aipager help 123456789:AA...`) was echoed in the "Unknown subcommand" error; it is now shown as `<redacted>`.
- **The `safety:` section of `policy.yaml` is now enforced.** Paths and commands you listed under `safety:` (`deny_paths_no_access`, `deny_paths_no_write`, `deny_bash_patterns`) were read and shown by `aipager doctor --safety-check`, but no turn was ever held to them: every member's turn used only aipager's built-in list, so a folder you protected there (say `/srv/secrets/**`) was not protected. They now apply to every role except owner, admins included, next to the built-in list: reads, writes, searches and Bash commands, also for a Telegram turn aipager cannot attribute to a sender. After a live reload, a change to them applies to messages sent after the reload; a turn already running, or a message already waiting, keeps the old list until it ends. Owners are not affected, and with no `safety:` section nothing changes. `aipager doctor` now warns about a `safety:` `deny_paths_no_access` path with no leading `/` or `~`, because such a path can match in any folder, so it blocks every search of every role except owner.
- **An admin's search could read the bot token and Claude Code's credentials.** A group `admin` (or a custom role with `bypass_role_denies`) had its `Grep` and `Glob` checked only on the folder named in the call, so a `Grep` of `~` or `/` (or with no folder from a session in your home folder) searched `~/.config/aipager` and `~/.claude` and printed matching lines, and a `Glob` such as `/home/you/.config/aipager/*` (or `/home/you/.config/aipager.yaml`, which Claude Code looks for in every folder under `~/.config`) listed their files. An admin's search is now denied when the folder it searches is one of aipager's protected folders, lies inside one, or holds one (`~`, `/`, the folder above your home folder and `/tmp` all hold one), with a reply that says to search inside a project folder instead. Searches of a project folder are unaffected. Owners see no change, and nor do `user` and `read_only` members, whose searches already stay in the project. If your own account is an `admin` (an install that aipager set up from an older version, or one where you chose not to be the owner), this applies to your own searches too: make yourself `owner` in `aipager config` to keep searching your home folder.
- **A person in two chats got the role of whichever chat came first in `aipager.yaml`.** Someone listed as `user` in a group and as `owner` or `admin` of their own DM could send prompts in the group with their DM rights (Bash, writes outside the session folder, any slash command, joining a turn you typed in the terminal), or a group admin was cut down to a lower role from another chat, depending only on the order of the chats in the file (which the setup wizard changes whenever you edit a chat). A person's role is now always the one in the chat they act in: the chat a message, command or tap came from, else the session's own chat; a sender who is not a member there runs under the safety floor. A single-chat install sees no change.
- **Removing a member now takes effect at once, and a reload can no longer let everyone in.** A live reload (SIGUSR1, which the docs tell you to send after a hand-edit) while `aipager.yaml` was moved aside switched the daemon to personal mode, where anyone who wrote to the bot was authorized as an admin. A daemon with scopes now keeps its previous scopes and logs a warning when the file is missing; only a restart leaves scope mode. `aipager config` also never sent the reload: it said to restart the daemon, and until then a removed member kept their access. It now reloads the daemon live after every scope or member change made from the edit menu (it still says to restart when it cannot find the daemon for sure, and after a new bot token, and says "Not applied" when the config on disk would be refused). The manual reload command in the docs now signals only the daemon: the old `kill -USR1 $(pgrep -f 'aipager start')` also hit any shell or container running aipager, which SIGUSR1 stops. A reload now also reaches what is already under way: a held message from someone who may no longer send in that chat (removed, or now `read_only`) is dropped with a 🤷 and the reply "Dropped: `@bob` is no longer allowed to send here.", and a running turn of someone removed or given fewer rights keeps only the strictest of its old and new rules for the rest of the turn (a turn typed in the terminal is not changed unless a Telegram message joined it, in which case it is narrowed when any owner loses rights; a promotion applies from their next turn). A group or DM added by a reload now receives plain messages and gets its `/` menu (before, only commands worked there until a restart), and a removed one stops receiving them. An install with only your own DM sees no change except that `aipager config` says "Scopes reloaded live" instead of asking for a restart.
- **A restricted group member could plant a startup script in your home folder or read your keys.** A `user` member's session starts in the daemon's folder when they pick none, and under the background service that is your home folder. Their writes were held to "the session's folder", which was then your whole home folder: they could write `~/.bashrc`, `~/.ssh/authorized_keys` or a `~/.config/systemd/user` service, which gives a shell on your machine to a role that has no Bash. They could also read your credential files, such as your SSH keys and the GitHub token in `~/.git-credentials`. A restricted turn (`user`, `read_only`, roles you define without `bypass_role_denies`, and turns aipager cannot attribute) now writes and searches nothing in a session folder that is your home folder, `/` or a folder above your home folder (only its scratchpad), and the deny says so in plain words. `/new` and the Mini App no longer let such a member start a session there: the Name card says "Pick a project folder: create one with New folder, or ask an admin to start the session.", and New folder still works inside your home folder (it must be a new folder, not one you already have, and not `bin` or `node_modules`). A stored default folder for new sessions that is your home folder is ignored for them. Their roles also can no longer read, write or search `~/.ssh`, `~/.gnupg`, `~/.aws`, `~/.config/gh`, `~/.git-credentials`, `~/.netrc`, `~/.docker/config.json`, `~/.kube`, `~/.config/gcloud`, `~/.azure`, `~/.password-store`, `~/.pgpass`, `~/.npmrc` or `~/.pypirc`. This is a role default: if your `policy.yaml` sets `deny_paths_no_access` for a role, your list replaces it for that role. Owners and admins see no change, and nor does an install with only your own DM.
- **A group member could drive your private session by typing its name, and your terminal sessions were shown in the group.** On an install with a DM and a group, a session you started in the terminal (`aipager session <name>`) sent its cards, answers, permission prompts and files to the group, and after a restart became a group session for good. Separately, every session has an internal name that ends in its chat's id (for example `api__d555`), and anyone in the group could type `/api__d555 <prompt>` to send a prompt to your private DM session, switch the group to it, or send it a file. A session started in the terminal now belongs to the owner's DM (with two DMs, the owner's, not the first one listed), and every session gets its chat as soon as aipager sees it. A session name typed in a chat the session does not belong to now answers "Unknown session" and does nothing. A terminal session that an earlier restart already moved to the group stays the group's (aipager cannot tell it from a real group session): end it, delete it from the group's ended sessions (`/status`, ⚫ Ended, then 🗑 next to it), and start it again. An install with only your own DM, and personal mode, see no difference.
- **Any group member could use any button, including `read_only` ones.** A tap was checked only for membership of the chat, so a `read_only` member could approve a command (and add a standing "Allow always" rule), stop, retry or compact someone's turn, switch a session to Auto from an admin's `/mode` card, and install the voice extra and restart aipager; and a `user` who tapped Resume as Auto in a group could resume your private DM session of the same name in Auto, with its last response posted in the group. Every button now checks the tapper's role in that chat: `read_only` can look but not act, answering Claude needs the role's `can_approve`, switching to Auto (Yes, switch or Stop task & switch on a card that switches to Auto, and Resume as Auto) needs an admin, like `/mode auto`, installing the voice extra or restarting aipager from its offer needs an admin, like `/update`, a button for another chat's session does nothing, and Resume acts only on the session the button names. Resuming a session that was in Auto (typed `/resume x1`, the picker, Resume on the `/new` name card, or the Mini App) brings it back in Ask for anyone who is not an admin, and the reply says "Resumed x1 in Ask: Auto needs an admin." Your own DM and personal mode behave exactly as before.
- **An owner's message could hand a running turn the owner's rights.** In a group, when the owner (or anyone with more rights) sent a message to a session while a restricted member's turn was running, the rest of that member's turn ran with the sender's rights, for example with Bash. And a member's message that joined a turn typed in the terminal ran with no rules at all. A message from a different person now waits until the running turn ends (including any background agent the turn started) and then runs as its own turn with its own rules (a turn typed in the terminal counts as the owner's, so only an owner's message joins it). If one joins a running turn anyway, the turn keeps the strictest rules of everyone in it. Your own messages are never held, so an install with only your own DM sees no difference; if aipager set up your DM from an older install (as an admin), a Telegram message you send while a turn you typed in the terminal is running now holds the rest of that turn to the same safety rules as your other Telegram messages.
- **A restricted group member could run a turn with no rules.** A slash command is typed into Claude without the `[via Telegram]` line that tells aipager's safety hook a prompt came from Telegram, and a message to a session whose last driver aipager no longer knew (removed from `aipager.yaml`, or never known) got no such line either. The hook read both as prompts typed in the terminal and allowed every tool, so a `user` member could get a shell with `/x1 /deliver <anything>`, a file caption, `/new x1 /<command>`, or a message held back before they were removed. Every Telegram message now carries the line, labelled with the person who sent that message (Claude was also told the wrong person when one member used `/x1` after another drove the session), and that person becomes the session's driver. Members whose role does not bypass role rules (the built-in `user` and `read_only`) may send only the slash commands on the Commands keyboard, `/compact` and model switches; anything else gets "That command needs an admin." and a 🤷. A slash command that reaches Claude from Telegram is held to its sender's rules, and the same command typed in the terminal later in that session runs under the latest Telegram turn's rules (aipager cannot tell the two apart). What owners and admins can do is unchanged, and an install with only your own DM, where you are its owner, sees no difference; if aipager set up your DM from an older install (as an admin), slash commands from Telegram now follow the same safety rules as your other Telegram messages.
- **A message could go to another chat's session.** On an install with more than one chat (group scopes, or several people's DMs), a message that was not a reply went to whichever session had last answered anywhere, so text, a voice note or a file sent in one chat could be typed into a session that belongs to another chat, and a bare `/stop`, `/perms`, `/clearqueue` or `/diff` could act on it. Each chat now has its own target, so a plain message no longer goes to a session that belongs to another chat.
- **A restricted user could read the bot token through a `~name` path.** Claude Code expands only `~` and `~/` in a tool's path and reads `~root/…` as a folder name under the current folder; aipager expanded it to that user's home, so `~root/../../.config/aipager/config.yaml` from a project under your home passed the check while Claude Code read your real config. Tool paths are now read exactly the way Claude Code reads them (only `~` and `~/` expand, and `~//` keeps your home folder), and a file path or search folder containing a NUL byte is refused.
- **A `/new` prompt could borrow the tapper's rights.** When `/new` hit an existing session name and someone else tapped Resume or Replace, the queued prompt was credited to the tapper. It is now credited to the person who typed it.
- **Retrying someone else's prompt could borrow the tapper's rights.** A prompt sent with no explicit sender (a Retry of another member's prompt, `/compact`) was recorded as written by whoever last drove the session, so an owner's second Retry of a member's prompt ran it with the owner's bypass. The author is now recorded only from the real sender. Paths are also trimmed the way Claude Code trims them, so a leading space can no longer hide a protected folder from the checks.
- **An auto-compacted restricted turn ran with no safety policy.** After Claude Code compacts a long conversation, the newest transcript entry is its own summary. Enforcement read that as a prompt typed in the terminal (unrestricted) and also as the start of a new turn, clearing any block. Entries Claude Code writes itself (compact summaries, meta entries) are now skipped, so the turn keeps the rules of the prompt that actually started it.
- **Restricted Telegram users no longer get Bash.** The Claude session runs as the same OS user that owns aipager's config (including the bot token) and the per-turn policy file in `/tmp`, so a restricted turn with a shell could rewrite that file through a glob no command pattern can anticipate (`sed -i … /tmp/*-policy-*.json`) and give itself the owner's rights. Command patterns are a filter, not a boundary, so the built-in `user` and `read_only` roles now deny `Bash` and every other tool Claude Code runs code with (PowerShell, Monitor, REPL, Workflow, and the prompt schedulers CronCreate and RemoteTrigger), plus `SendMessage` (it can hand a prompt to another local session, which runs it unrestricted) and `EnterWorktree`/`ExitWorktree`. `owner` and `admin` keep Bash. A role you give Bash back in `policy.yaml` (name it in `allow_tools`, or replace `deny_tools`) is held to best-effort rules only, and `aipager doctor` now warns about every role a member holds that can run code, `admin` included. **If your `policy.yaml` already sets `deny_tools` for `user` or `read_only`, your list replaces the new default and those roles keep Bash**: run `aipager doctor` after upgrading. A Telegram turn aipager cannot attribute to a sender (an expired or missing permission note, Telegram text no note matches) now runs under a floor that is as strict as the built-in `user` role: no code-running tools, writes and searches confined. The Retry button now runs as whoever tapped it when they sent the prompt being retried, so an owner's Retry of their own message keeps Bash (it used to run with no sender); a Retry of someone else's message still runs on the floor.
- **Restricted users' file writes stay inside the project.** `Write`, `Edit`, `MultiEdit` and `NotebookEdit` from a restricted turn now land only inside the session's folder (as Claude Code reports it, never as the tool call claims) and its Claude Code scratchpad; your shell startup files, `~/.ssh`, other projects and aipager's files are denied, and so are the folder's own `.claude/`, `.git/` and `.mcp.json`, which make Claude Code or git run commands. Owners and admins are not confined. A restricted user can still change code in the project that you later run yourself.
- **Grep and Glob could read protected files, including the bot token.** They checked only the folder a search started in, not where its glob reached, so a search of `~/.config` for `aipager/**` read `~/.config/aipager/daemon.env`, and a search of `/tmp` for `claude-policy-*` read other sessions' policy files. A restricted turn's search is now allowed only from inside the session's folder or scratchpad, from a folder that holds no protected path, and with plain relative globs (no leading `/`, `~` or `$`, no `..`, no `#` or `!`, no `\` escapes); anything else is denied. Searches of the project are unaffected, unless you added a protected-path rule without a leading `/` or `~` (such as `**/.env`): that rule can match anywhere, so with it in place every restricted search is denied. Admins' searches are covered in the admin entry above.
- **A safety check that failed let the tool call through.** If deciding on a tool call raised an error (for example a NUL byte in a path) or the hook ran out of memory while deciding, the call was allowed. It is now denied, unless the session's rules could be read and grant the owner's bypass.
- **The file tools could reach aipager's own `/tmp` control files.** The policy file (`/tmp/claude-policy-<session>.json`) and the notes, status, reply and dtach files were not protected paths, so a restricted turn could Write its policy to the owner's bypass. They are now protected for Claude Code's file tools (Read, Write, Edit, MultiEdit, NotebookEdit, LSP, Grep, Glob), through symlinks, and on macOS (where `/tmp` is `/private/tmp` and the disk ignores case) in every spelling. This protects them from the file tools only; the restricted roles are protected from a shell by having none. A session may still read its own reply file, which aipager points it to when you reply to an older message.

### Fixed
- **`aipager doctor --fix` finds a Claude login for the service again.** `aipager service install` always creates `~/.config/aipager/daemon.env`, often empty, and `--fix` then asked "Try to discover one automatically?" and did nothing, because the file already existed. It now looks in the same places (an old `config.env`, then your login shell) whenever the file holds no credential, adds the line it finds while keeping the file's other lines and its 0600 mode, and says where it came from. The token is never printed.
- **`aipager session kill --help` and `aipager session ls --help` show help.** `kill --help` used to look for a session named `--help`; both now print their usage (`-h` too) and touch no session.
- **The `/settings` model list marks an older model you chose.** A chat whose New sessions model is one taken off the list (Sonnet 5, Haiku 4.5) now sees it marked as the choice instead of no row marked.
- **Problem reports say when an error came from the Mini App.** Errors the Mini App logs are recorded as the Mini App's, as the report's description always said, instead of the daemon's.
- **The docs match aipager again.** The hook reference (`docs/hooks.md`) is rewritten from the code. The security model now says plainly that aipager's own hook can refuse a tool call and that Auto runs without Claude Code's permission prompts, and it lists every host aipager connects to. The architecture page lists the files aipager writes, including Claude Code settings it changes at start. Troubleshooting no longer suggests restoring backups that were never made, and its `aipager doctor` table matches the real checks. Uploaded files and voice notes are documented where they really go (`/tmp/aipager-files`). There is a new reference for every `aipager` command. The README no longer offers an Arch (AUR) package that is not published yet.
- **Claude Code waits less on aipager's hook.** Claude Code runs aipager's hook before and after every tool call and waits for it, and runs its status line helper on every refresh. Both spent most of their start loading parts of aipager they never use; they now load only what they need. After a tool call and for the status line, a start takes about 22 ms instead of 74; before a tool call and at the end of a turn (which read the session's permissions) about 72 ms instead of 91, and 56 instead of 76.
- **The Mini App opens faster.** Its page (about 216 KB) is now sent compressed to any browser that accepts it, which Telegram's in-app browsers all do: about 55 KB over the network. Other clients get the same page as before.
- **An odd line in a Claude Code transcript no longer freezes the busy card.** A line nested too deeply to read, or one that is not the shape Claude Code writes, is skipped like a torn line by every transcript reader (the card, the queue checks, the answer, the hook's own reads), instead of stopping that reader for the rest of the turn.
- **The Nix flake builds again.** It now pins nixpkgs to the NixOS 26.05 release in a `flake.lock`, instead of following nixos-unstable, where a failing test in one of its Python packages had broken the build since early October.
- **`aipager uninstall` takes aipager out of Claude Code's settings.** It left the hooks and the status line that `aipager config` added to `~/.claude/settings.json`, so afterwards every Claude Code session ran a program that was gone, with a hook error on each event. Uninstall now removes exactly those entries (your own hooks, your own status line and every other setting stay), keeps the file as it was as `settings.json.bak.<time>`, and says what it removed. A file it cannot safely rewrite (a link, unreadable, not valid JSON, not in the shape Claude Code reads) is left as it is, with what to remove by hand, and a hook of your own that still mentions aipager (a wrapper script) is named, not removed. Claude Code sessions already open keep the hooks they loaded until you restart them.
- **`aipager uninstall` says what it keeps.** It keeps aipager's data on purpose, so a reinstall picks up where it left off, but it only listed what it removed, and its help said it removed the "state". Before asking, it now also lists each kept folder and file that exists (session folders, problem report records, the log of permission answers, Telegram rate-limit history, people who tried the bot without access), and at the end it prints the `rm -rf` command that removes them too. What it keeps has not changed.
- **`aipager status` shows a session that is waiting for you.** A session waiting on a permission or a question read `BUSY` in `aipager status` and `aipager session ls`. It now reads `WAITING`, with what it waits for when that is known (for example `permission: Bash: make deploy`), and `--json` adds `waiting_kind` and `waiting_summary`.
- **A permission answered "No" in the terminal no longer leaves the card waiting.** When you chose "No" (or pressed Escape) in Claude Code's own permission dialog at the computer, Claude Code ends the turn without telling aipager, so the card kept saying it was waiting for an answer for up to 5 minutes. aipager now notices within a few seconds, ends the turn and shows `Denied in the terminal` (or `Stopped in the terminal` for a question).
- **The memory-cap notice says what really happened.** When aipager's hook ran out of memory, the notice said the tool call "proceeded normally". In fact the hook stops: if it was checking a tool call, Claude Code almost always refuses that call (Claude can try it again), otherwise only that one event is skipped. The notice now says so, and points to its Report this button (or to `aipager report` when the install has no single owner).
- **When the daemon stops on an unexpected error, its log now says where.** A fatal error in `aipager start` used to reach the log as one line (`aipager hit an unexpected error.` and the error's type and text), with nothing about where it happened. The full error, with every step that led to it, is now logged first (`aipager stopped on an unexpected error`, see `aipager logs`).
- **A permission prompt that was waiting when aipager restarted comes back waiting.** The session used to come back as "Working" and the prompt's buttons answered nothing. Now the busy card and the pinned bar say it needs you, and Allow, Deny and Allow always on the card, or Allow and Deny on the prompt's own message, answer it (typed into Claude Code's dialog when the hook has stopped waiting). A single question asked by Claude comes back the same way. If the prompt was answered in the terminal meanwhile, it was asked by a subagent, or it was a question with several parts or several choices, it is not brought back and the session continues as before.
- **An old Allow or Deny on a closed prompt types nothing.** A tap on the answer buttons of a prompt that is known to be over (answered by an earlier tap or a double tap, answered in the terminal so its tool already ran, its turn ended, or a prompt a restart did not bring back because it was answered meanwhile or could not be saved and read back) typed its keys into Claude's input. It now answers "already answered", also after a restart. A prompt nobody answered that aipager stopped waiting on after 5 minutes without news is not known to be over: its buttons still answer Claude's dialog.
- **A button on a message from before a restart acts on its own session.** The Stop, Allow, Deny and menu buttons find their session through a numbered list that was rebuilt in a new order after every restart, so a button on an older message could act on another session in the same chat; Stop on an old card could stop a different session's turn. The list is now saved with the sessions. Buttons on messages sent before this update answer "That session is no longer available" instead of guessing.
- **A turn still running when the daemon restarts keeps a live card.** The restarted daemon kept the card but left it frozen and showed the session as idle until Claude's next step, which for a plain written answer is its very end; an answer longer than 3 minutes even lost its card. Now the session shows as working at once, the card keeps ticking with its time counted from when the turn started, and a message you send meanwhile waits for the turn like during any other.
- **The audit log now marks a tapped Deny as a refusal.** Every Deny tap was written to `~/.claude/aipager-audit.jsonl` with `"denied": false`, so filtering the log for refusals showed only the ones made by chat rules and safety blocks. A Deny tap now records `"denied": true`, whether it was answered through Claude Code's hook or typed into its dialog.
- **A Continue tap's line in the chat now shows ▶️.** The line that says who answered a prompt always showed a plain dot for Continue, because it looked the icon up under a different word than the one the tap reports.
- **A permission prompt that came before the working card now says who answered it.** When Claude asked for a permission before the turn's working card was in the chat (in a busy group the card can come several seconds later), the prompt was sent as its own message, and Allow or Deny on it typed keys into Claude Code's dialog instead of answering through aipager's hook, and the chat never got the "✅ x1 · Allowed by `@bob` · ..." line. That message now works like the prompt on the card: the answer goes through the hook while it is still waiting (20 seconds), with the same role checks, and the same line is posted in the session's chat and written to the audit log. Keys are typed only when the hook has stopped waiting.
- **A Deny typed into Claude Code's dialog no longer leaves the session working for 15 minutes.** When the hook has stopped waiting, Deny picks the dialog's last row ("No, and tell Claude what to do differently"), which ends Claude's turn the way Stop does, with no sign that the turn ended. aipager kept the session as working ("tool still in flight") until its 900 second limit, and held new messages until then. It now sees the turn end (Claude writes it to its transcript at once, otherwise after at most 10 seconds when nothing shows Claude carrying on): the card says "🚫 x1 · Denied" (with who denied it in a group), the session is ready for the next message, and messages held while the prompt was open are sent.
- **`aipager config` and `aipager miniapp` now tell you a restart command that exists.** After a change that needs the daemon restarted, they said to run `aipager service restart`, which is not a command. They now say to run `aipager service stop` and then `aipager service start` (on Linux, `systemctl --user restart aipager` also works), or to stop a foreground `aipager start` and run it again, the same as `aipager setup` says.
- **A session aipager had not yet tied to a chat no longer shows up in every chat.** On an install with more than one chat, a session with no chat recorded (for example one started while the daemon ran with no chats set up, before `aipager config` added them without a restart) was listed in every chat's `/status`, keyboard, Mini App and `/resume`, could become any chat's target for plain messages, and its buttons worked from any chat, while its messages went to one chat. Such a session now belongs to no chat until aipager gives it one, which happens as soon as aipager sees it (its name's chat, else your own DM, as for any session started in the terminal); a reload that adds your first chats now gives one to every session at once. The daemon log warns if one is ever found without a chat. An install with only your own DM, personal mode and a legacy `team.yaml` install see no difference.
- **A group member's confirm card stays theirs after a daemon restart.** In a group, the End, Restart, Delete and mode-switch confirm cards and the session pickers answer only the person who asked for them, but aipager forgot whose card was whose when the daemon restarted, so afterwards anyone in the group could confirm someone else's End, Restart or Delete, or switch their session's mode. aipager now saves whose card each one is with the session state (the newest 4096 cards), and forgets it for a group that is no longer set up or that Telegram moved to a new id.
- **The `/stop`, `/rename` and `/diff` pickers and the "Resume x1 as:" card answer only the person who asked.** In a group, another member's tap on them now gets "This is `@alice`'s card." (with the command to send for their own, for example "Send /stop for your own.") and changes nothing, like the other pickers. A private chat, and a group in personal mode, work as before.
- **A group upgraded by Telegram keeps the folders the Mini App created for it, and a second upgrade keeps your notes in `aipager.yaml`.** The folders you made from the Mini App stayed tied to the old chat id, so a restricted member could not start a session in them after the upgrade. And when a second group was upgraded, aipager rewrote the whole file and dropped its comments; it now changes only the lines it must.
- **A group the bot can no longer reach is reported once at start.** If a group in `aipager.yaml` was deleted, the bot was removed from it, or it was upgraded while the daemon was stopped without Telegram saying to which id, the daemon log now has one warning naming the group and what to check (the old id, `aipager config`). Nothing is posted and nothing retries.
- **`aipager config` no longer mentions a daemon that is not running.** When a change could not be applied because the config has a problem, it said "The daemon keeps its previous config" even with no daemon running. Without a daemon it now says only what is wrong and that nothing was applied.
- **What you add at the end of the first `aipager config` run, or by resuming an unfinished group, now applies at once.** The edit menu already reloaded the running daemon after a change, but a group or person added at the end of the first run, or a group you finished after the wizard asked to resume it, was only written to `aipager.yaml`, and the daemon kept ignoring it until a restart. These now reload the daemon live the same way (once, however many you added), say "Not applied" when the config on disk would be refused, and say to restart when the wizard cannot find the daemon for sure. When no daemon is running, nothing is sent, as before.
- **Adding a DM for someone who already has one no longer replaces their settings.** Add a DM scope (in the edit menu, or Add a person at the end of the first run) for a person who already had a DM set up replaced that DM, with its role and blocked tools. It now says "This person already has a DM set up. Use Edit a member to change their role." and changes nothing. An id that is already a group's is refused too.
- **`aipager config` no longer offers a blocked-tools edit that does nothing.** Edit member deny_tools for an owner or admin (or a role of yours with `bypass_role_denies`) changed a list their role ignores. It now says, for example, "`@alice` is an admin: per-member blocked tools do not apply to this role." and changes nothing. For `user`, `read_only` and other roles it works as before.
- **Your own terminal work is no longer blocked by a group member's rules.** When Claude Code asked for permission, aipager decided whether to answer Deny itself from the rules of whoever sent the session's last Telegram message, not of whoever started the running turn. So if a `user` member had driven a session last and you then typed in its terminal, an Edit could be blocked with "⛔ x1 · Edit blocked for `@bob` (role user)". Now a turn typed in the terminal is never blocked by a member's rules, a member's turn uses that member's rules, and a turn several people started is blocked when any one of them may not use the tool, naming that person. If aipager does not know whose turn it is (it was already running when the daemon restarted), it still uses the last sender's rules, or the group's own list. In a private chat with you as the owner nothing changes, unless you gave that chat its own list of blocked tools: a turn typed in the terminal is then no longer blocked by it.
- **The reply to someone not on an older team.yaml install's allow-list no longer points to a menu that does not exist.** It said to edit team.yaml or use "Review pending users" in `aipager config`. It now says: "Ask the operator to add your Telegram user ID (N) with `aipager config`." `aipager doctor`'s hint for a team without an admin now names the real menu entries (Edit a member, then Set role).
- **The list of people who messaged the bot without access stays small and cannot be corrupted.** `~/.claude/aipager-pending-users.json`, which `aipager config` reads to find new groups and people, grew forever and could be left half written by a crash or two writes at once. It is now replaced whole on every write, readable only by you, keeps the newest 200 people and drops anyone not seen for 30 days. A file from an older aipager still works; a damaged one is read as empty and replaced on the next write.
- **In a group, a bare `/kill` or `/stop` no longer acts on someone else's session.** A bare `/stop`, `/mode` (`/perms`), `/kill`, `/restart`, `/rename`, `/delete` or `/diff` acted on the one session it made sense for, so when only one was left, bob's `/kill` asked to end alice's session and his `/stop` stopped her work with no question. In a group these now act only on your own current session (through the usual confirm), and only when the command makes sense for it; otherwise they always show the picker, even with one session. `/kill x1` and the other commands with a name work as before, and so does your own DM.
- **"Which session?" no longer makes you send your message twice.** In a group, the buttons under "Which session?" (and "x1 has ended. Which session?") only picked the session, so you had to send your message again. Tapping one now also sends that message (a text, a voice note's transcript or a file) to the session you picked, as you, with the same checks as any message you send there, and the question changes to "Sent to x2.". Only the person who sent the message can use the buttons, and only for ten minutes: after that a tap only picks the session and says "That message is too old to send; send it again." ▶️ Resume still only brings the session back, and the question now says to send your message again afterwards.
- **Setting up a group with `aipager config` works again.** Auto-detect for a group member returned the oldest message the bot had, so after the first member every attempt found the same person and said "already on the allow-list. Ask someone else to mention." forever; the group auto-detect also picked the oldest group. It now takes the newest message from someone not added yet, asks "Is this the person to add?" (answer No and it looks past them), and a group whose test message did not arrive is skipped on the next try. While the daemon runs it receives every message for the bot, so the wizard found nothing (or got an error it showed as "nothing detected"): it now reads what the daemon noted instead, and says which it does ("Watching through the running daemon" or "Watching Telegram directly"). For that the daemon now notes who sends the bot a message in a group it does not serve yet (the group's id, title and type, and the person's id, username and name) in `~/.claude/aipager-pending-users.json`, as it already did for non-members of a group it serves. It still never answers in such a group. A DM from someone who is not set up is answered as before and not noted, so with the daemon running, add a person's DM by pasting their id. Your own DM in the first run is still read from Telegram directly (the newest DM now, not the oldest), and when Telegram says another program is reading the bot's messages, the wizard now says so instead of "nothing detected". Group auto-detect also looks past groups already set up, so no test message goes to a working group. The "Is this the person to add?" question also appears when you add a person's DM.
- **You can add a member to a group, and adding a group twice no longer removes its members.** There was no way to add someone to a group that was already set up, and the obvious workaround, "Add a group scope" for the same group, replaced the group's whole member list with the new people, you included. The edit menu now has Edit a scope → Add a member for a group: it captures the person the same way, asks for their role, adds them to the group as it is on disk (everyone else keeps their place and role) and reloads the daemon live. "Add a group scope" for a group already set up (also under the id it had before Telegram upgraded it) stops with "This group is already set up. Use Edit a scope → Add a member." and changes nothing.
- **Adding a group no longer blocks file edits for `user` members by default.** The wizard's optional rule "Enable default deny_tools = [Write, Edit]?" defaulted to yes and promised an admin override that does not exist: every Write and Edit from a `user` member's turn was denied with nothing to tap. It now asks "Block file edits (Write, Edit) for `user` members in this group? Admins and the owner are not affected." and defaults to No. Groups set up earlier keep the rule they have (Edit a scope → Edit scope deny_tools removes it). The notice for a blocked call now reads "⛔ x1 · Edit blocked for `@bob` (role user)" with the call's summary below, instead of naming a config key.
- **A group Telegram upgraded to a supergroup no longer goes silent.** Making a group public, turning on topics, passing 200 members or changing some admin rights gives the group a new chat id. aipager ignored the group from then on, every post to it failed (the pinned status bar retried every minute for good), and the group's sessions were left behind, with nothing said anywhere. The daemon now follows the upgrade by itself: it moves the scope in `aipager.yaml` to the new id, moves the group's sessions, message targets and settings with it, logs a warning with both ids and posts one line in the group: "This group was upgraded by Telegram. aipager moved with it, nothing to do." "Test bot reachability" in `aipager config` shows the new id of an upgraded group, and `aipager doctor` on an install configured with `aipager.yaml` names its scopes instead of saying "personal mode (no team.yaml)".
- **In a group, typing a keyboard word no longer acts like the button.** The keyboard's buttons are plain words (`stop`, `status`, `new`, `Clear`, `Opus`, `Continue`, a session's name), and a bot that is a group admin receives every message, so a member who typed just "stop" or "Clear" in the conversation stopped or wiped a session. In a group every keyboard button now starts with a small square (`▫️ stop`), and only that marked text counts as a tap; the bare word is ordinary chatter. `@aipagerbot stop`, or `stop` as a reply to one of the bot's messages, still works. After upgrading, a tap on a button of the group's old keyboard may be ignored: send `/start` once to give the group the new keyboard. Your own DM's keyboard has no marker and works exactly as before.
- **In a group, browsing the keyboard no longer changes everyone's keyboard.** Templates, Commands, Model › and « Back each posted a new message that swapped every member's keyboard, and « Back followed whoever had browsed last, in any chat. In a group they now answer as a reply to the person who tapped, and change only that person's keyboard; « Back goes up from where that person is. Each chat (and in a group each person) keeps its own place in the menus. Your own DM looks exactly as before.
- **A `read_only` member is told their role once.** Every message a `read_only` member sent got the reply "your role is read_only; you can use /status but can't drive sessions.", so in a group they got it on every line they wrote. They now get it once per chat until the daemon restarts, and nothing after that (no reply, no reaction).
- **In a group, everyone can see who stopped, ended or switched a session, and a confirm card belongs to whoever asked for it.** A tap on a button is seen only by the person who taps it, so the group saw "⚠️ x1 · Stopped" or "⏹ Ended x2" with no name, and anyone could tap End on a card someone else had only opened to look at. In a group, the results now say who did it: a Stop ("⚠️ x1 · Stopped by `@bob`"), End, Restart, Delete, a mode switch from `/mode` or the Ready card, a model switch from the Ready card, and a `/settings` change. The End (`/kill`, ⋮ End session), Restart, Delete and mode-switch confirm cards, and the session pickers of `/kill`, `/restart`, `/delete` and `/mode`, now answer only the person who asked for them: anyone else's tap, Cancel included, gets "This is `@alice`'s card. Send /kill x2 for your own." and changes nothing. Your own DM looks exactly as before.
- **`/app` in a group no longer sends people to a chat that refuses them.** It told every member to DM the bot, but a member without their own DM set up is refused there. In a group, `/app` now tells only members whose own chat with the bot is set up to DM it, and anyone else "The Mini App opens from your own chat with the bot. Ask the operator to add you." Group `/` menus no longer list `/app`; your DM's menu still does.
- **Anonymous admins and channel posts are told to post as themselves.** A message from a group admin with "Remain anonymous" on, or posted as the group or a channel, was told to ask for its sender id to be added to the allow-list, and that id was saved as a pending user, but Telegram gives every such message the same id (1087968824, 136817688 or 777000), so adding it would let in every anonymous admin. Such a message now gets "Post as yourself to use the bot." once per chat until the daemon restarts, and nothing else happens; the id is never saved as pending, and `aipager config` refuses it when typed or auto-detected.
- **In a group, a message no longer goes to someone else's session after yours ended.** When your own current session had ended and one other session was running, your message went to that one, which may be another member's. You are now asked "x1 has ended. Which session?" with a button per running session and "▶️ Resume x1", and nothing is sent. Someone who never picked a session still goes to the only one running. A DM is unchanged.
- **A session not yet tied to a chat now carries that chat's rules.** In the rare case of a session aipager had not yet tied to a chat, the rules written with each message left out the chat's own denied tools; they now use the session's chat (the owner's DM when none is known), as its messages already do.
- **In a group, one person's message or Clear could go to another person's session.** The group had one current session, and it moved to whichever session had answered last, so alice's "`@aipagerbot` continue" went to bob's x2 when x2 had just answered, and bob's keyboard Clear wiped alice's x1 with nothing saying which session it cleared. In a group each person now has their own current session: the one they last switched to, sent a message to, replied to or started. A session's answer does not move it. A person with no current session while more than one session runs is asked "Which session? Reply to one of its messages, or send /x1 your message." with a button per session, and nothing is sent; with one session running, it goes there. The pinned bar no longer shows a "Messages go to" line in a group, since that differs per person. A DM works as before: your next message goes to the session you last used or that last answered you.
- **In a group, two people starting or renaming sessions no longer cancel or hijack each other.** When one member sent `/new` while another's new-session card was open, the first card was cancelled and its owner's reply went to Claude as a message. A rename question took the next message from anyone in the group, so a member's "thanks" could become a session's name, a real message of theirs was lost as a bad name, and a second member's rename replaced the first. Each person now has their own new-session card and rename question: in a group the card shows whose it is, another member's reply to it gets "This card is `@alice`'s. Send /new for your own." and goes nowhere, and only the person who asked answers a rename. A rename question now also stops waiting after 10 minutes, or as soon as that person does something else (a command, a button, or a message that is not the answer), like the new-session card already did, and says so. This applies in a private chat too: while a rename waits, `status` and the keyboard's menu buttons no longer become the new name, and `stop`, `kill`, a template or a reply to another message close the rename instead.
- **In a group, the bot now acts only on messages meant for it.** A bot that is a group admin (it needs that to pin the group's status bar) receives every message in the group, and aipager typed each of them into the group's session: a member's "lunch?", a screenshot or a voice note became a prompt that ran with that member's rights. In a group aipager now acts only on a command, a reply to one of its messages, a message that mentions it, or a tap on its keyboard; everything else gets no reaction and no reply. The bot's own mention is removed before anything else reads the message, so "`@aipagerbot` fix the tests" reaches Claude as "fix the tests" (Claude Code reads `@word` as a file), "`@aipagerbot` status" and "`@aipagerbot` x2" work like "status" and "x2", "`@aipagerbot` x3" answers the new-session card, "`@aipagerbot`" alone shows where messages go, and an aipager command after the mention ("`@aipagerbot` /stop") is not typed into Claude: the bot asks you to send `/stop` on its own. `/x1@aipagerbot`, which Telegram sends when you pick `/x1` from a group's menu while other bots are in the group, now switches to x1 instead of answering "Unknown session: x1@aipagerbot", and so do `/x1@aipagerbot fix it`, `/x1@aipagerbot stop` and a caption starting with `/x1@aipagerbot`. The cards that asked a group to "send a message" (the new-session card, the rename question, the Ready card, the reply to `/x1`, `/start` and `/help`) now say to reply to the message or mention the bot, which is what reaches a bot in privacy mode. Editing a message no longer does anything (it used to fail with an error in the log). In your own DM the cards read as before; the only changes there are that editing a message does nothing, a mention of the bot is removed from what reaches Claude, a message that is only "`@aipagerbot`" shows the home screen instead of starting a turn, an aipager command after the mention ("`@aipagerbot` /status") gets a reply asking you to send it on its own, and `/x1@aipagerbot` works like `/x1`.
- **A DM session's messages could go to your group.** On an install with a DM and a group, a DM session's permission answers (for example "Allowed · Bash: cat ~/private/notes.txt"), its file diff previews and its auto-deny notices were posted in the group, and its card was edited there instead of in the DM: `/stop` and the Mini App's stop left the DM card on "Working" with a Stop button that did nothing, and a question with two parts never showed the second part in the DM, so tapping the first part's buttons again answered the second blind. Retry and Compact also tried to delete a message in the group instead of the one you tapped. Everything about a session now goes to the session's own chat, and Retry and Compact delete the message you tapped. An install with one chat is unchanged.
- **With the Merged layout an answer could be replaced by a stale "Working" frame.** When a busy card update was still waiting to be sent as the turn ended, the answer could go out first and that older update land on top of it, so the chat showed only something like "Working · 7s" under your message while the answer was gone. Card updates still waiting when a turn ends now go out before the answer, and any that come later are dropped. The same now holds for every other way a card ends: a finished card moved under the message Claude took last, a card closed by a new prompt, "Stopped", "Blocked by safety policy", "Not taken by Claude Code", a background job that finished or lost its agent, and a "Compacting" card that timed out (which could also be left on "Compacting." for good).
- **The terminal stays attached when you switch mode or restart from Telegram.** `/mode`, `/restart` and Restart stop the session and start it again a second later, and `aipager session <name>` used to exit with the old session, leaving your terminal at a shell while the session ran on unseen. It now waits up to 15 seconds for the session to come back and reattaches by itself with one line (`→ name restarted, reattaching`), keeping the window title. A session that really ended (`/kill`, End, Claude exiting) returns to the shell after the wait, and Ctrl-C ends the wait at once. A session that keeps restarting is followed at most 5 times a minute.
- **Tool calls no longer wait on a long transcript scan.** Before every tool call, aipager's hook read Claude Code's transcript back to the prompt that started the turn, which on a long turn or a transcript of hundreds of megabytes cost seconds of CPU per call, more with background agents running. An owner's turn now reads no transcript at all, other turns read it several times faster and look closely only at lines that can matter, and one very long line (for example a large file Claude read) no longer multiplies the hook's memory use, which could get the tool call denied. What is allowed, denied or halted is unchanged.
- **The Mini App shows real context and cost after a restart.** After aipager restarted, every session in the Mini App read `0%` context and `$0.00`, and the header said `$0.00 spent`, until that session next updated Claude Code's status line, so an idle session kept showing zeros. The context also dropped to `0%` whenever a new turn started. The Mini App now reads the same status-line file `/status` reads, so it shows each running session's latest numbers right away. Ended sessions show what they showed before.
- **Switching Ask or Auto right after another switch works, and a confirm never switches the wrong way.** For 10 seconds after a switch or restart, a new switch was refused without a word: tapping "Yes, switch" did nothing and the button stayed. That refused tap also used up what the card was for, so tapping Yes again on a "Switch to Auto?" card restarted the session in Ask. A switch is now refused only while a restart is actually running, and then says so ("jim is restarting right now - tap again in a moment") and keeps the card working. A card that is out of date, because it was already used, a newer card replaced it, or aipager restarted, now says "This card is out of date - send /mode again" and changes nothing. Any switch that does not happen says why.
- **No more questions that answer nothing.** After a turn ends, Claude Code can run a helper in the background that drafts "what would you like to do next?" suggestions. aipager showed its question as buttons, as if Claude were asking you; picking one did nothing and no reply came. Such questions are no longer shown. Questions Claude itself asks, and questions from its own agents, still are.
- **The busy card moves at once, and whole.** When Claude takes a message you sent while it was working, the busy card moves down under that message. The new card used to appear as a bare "Thinking…" frame, get its timeline a moment later, and the old card stayed up for a few more seconds, so two cards showed at once. Now the new card arrives complete in one message (timeline and Stop button included) and the old one is removed right after it. It moves the moment Claude takes the message, from the same fast check that removes the Send now lines, not at the card's next update. Like the Send now lines, the move never waits for the flood manager and minimal mode does not stop it; only a Telegram mute does.
- **Running aipager's own tests no longer touches a live session's permission file.** When the test suite ran on the same machine as the daemon, one test removed a live session's permission file under `/tmp`, so the next turn that session started by itself (for example when a background task finished) was treated as a restricted user: Bash was blocked and the session stopped. Every test now keeps these files in its own temporary folder, and the run fails if a live session's file goes missing.
- **`/clearqueue` no longer interrupts the running turn when nothing is queued.** A command such as `/model` tapped while the session was idle left a record behind that nothing ever cleared, so a later `/clearqueue` during a turn believed a message was waiting in Claude and pressed Escape, which stopped the turn. `/clearqueue` and `/stop` now clear Claude's queue only when Claude Code's own transcript shows it holding a message (queued, and not yet taken, absorbed or discarded). With nothing queued there, `/clearqueue` still clears the messages aipager is holding back and says how many, or replies "Nothing to clear" (the running turn is left alone either way). A command's leftover record now expires a few seconds after it has run, so it no longer counts as queued.
- **One busy card per turn, and no card left showing Stop after its turn.** With background agents running and messages sent every few seconds, a turn could get two busy cards, and cards could stay on "Thinking…" with a live Stop button forever (a tap on one would stop whatever ran next). Every way a turn starts now goes through one step that gives the turn exactly one card: a second request for the same turn reuses it (and moves it if the turn's message changed), a request for a turn that already ended sends nothing, and the next turn's card waits until the previous turn's card and answer are settled. A card nothing owns any more (its turn ended and no finish will close it) is closed after 30 seconds as your layout says.
- **Background agents no longer confuse which message Claude is working on.** A tool call made inside a background agent made aipager think a new turn had started while Claude itself was idle. The next message you sent was then treated as queued: it kept its 👀, got no card of its own, and later got a second, stuck card for a turn that had already happened. Tool calls from an agent now never start a turn, and an agent the current turn does not own no longer adds its tool calls to that turn's card.
- **A turn's first steps stay on its own card.** When Claude started a new turn while the previous turn's answer was still going out (a queued message picked up, or a message sent meanwhile), the new turn's first steps and sentence showed up on the previous turn's card, marked done, and were missing from its own card. A background agent started in those first seconds could also stop being tracked, so the job ended while the agent was still running. The new turn's activity now waits those few seconds and then lands on its own card, in order.
- **An answer inside a background job replies to the message Claude folded in.** When Claude took in a message you sent while it worked, and background agents were still running, its answer replied to your earlier message. That message showed 👍 but never had an answer under it. The answer now goes under the last message it took in, as it already did outside a job.
- **The busy card follows your newest message while background agents run.** While a job's agents were running, its card stayed under the message that launched them, often far up the chat. A new message Claude takes now has the live card under it, with the running agents still shown, and the answer still replies to its own message. A message sent to the idle session starts a new turn: the earlier turn's card is settled where it stands with its steps, and the new turn gets its own card. A queued message picked up inside the job moves the job's card down to it.
- **A restart no longer leaves a busy card frozen with a live Stop button.** At startup, aipager closes the card of a session whose turn has ended ("Daemon restarted", Stop removed). If the turn is still running, it keeps the card and resumes it at that turn's next step, and closes it after 3 minutes if nothing more is heard. The state is also saved again after shutdown, so a card sent during it is not forgotten.
- **The message layout setting is respected again for turns that ran no tools.** Since 0.7.14 a `card`-layout ("Busy card + result") turn with no tool calls had its busy card deleted and the answer sent alone, while turns that ran tools kept theirs, so the chat looked random. Every turn now follows your layout: "Busy card + result" always keeps the card, "Replace with result" always removes it, "Merged" folds the answer in.
- **👍 no longer lags a second behind the busy card.** 0.7.18 delayed every reaction to stop 👀 blinking into 👍, which made 👍 arrive after the card. Now only 👀 waits: 👍 and every other reaction go out at once and cancel a 👀 still waiting, so a prompt to an idle session shows 👍 with its card and never flashes 👀.
- **No phantom "next turn" for a message Claude already answered.** A message sent while Claude was working, and folded into that same turn, could still get a second busy card once the turn ended, and later a bare "✅ Done" reply. This happened when Claude had not written any text since aipager last restarted. aipager now always sees Claude Code's record that it took a queued message, so the message turns 👍, the answer replies to it, and no extra turn is started.
- **Commands run from a session's scratchpad are no longer halted by the safety policy.** Claude Code gives every session a scratchpad under `/tmp/claude-<uid>/`, and the rule that stops a Telegram turn from launching `claude` or reading `~/.claude` matched the `claude` in that path, so an ordinary `cat`, `curl` or `ssh` run from there stopped the turn. That folder, `/tmp/claude-<uid>/` itself (it holds the scratchpads of every session of that OS user), is now exempt; the `claude` binary, `~/.claude` (including `…/../../home/you/.claude`), aipager's own `/tmp/claude-*` files and any glob or look-alike of the scratchpad path are still blocked. The `--resume` flag rule also no longer matches longer flags such as `--resume-from`. Rules you add in `policy.yaml` still see the command exactly as typed.
- **An owner's turn no longer loses its safety bypass halfway through.** A message typed in the terminal while a Telegram turn runs (Claude Code reports it as a new prompt the moment it is queued), a message from another local Claude session, or a Telegram message delivered a second time after a compact reset the turn to the strictest built-in rules, so the owner's next command could be halted. Such a prompt now keeps the rules the turn is running under. It can only make them stricter, never looser: a message from a less-privileged Telegram sender still lowers the turn to that sender's rules, and a Telegram message aipager cannot attribute still gets the strictest rules.

### Changed
- **The model buttons offer the current Sonnet and Haiku.** The pinned models in the Models keyboard and the Mini App's model pickers are now `claude-sonnet-5-5` (Sonnet 5.5) and `claude-haiku-5-5` (Haiku 5.5), in place of `claude-sonnet-5` and `claude-haiku-4-5`. The family aliases (`sonnet`, `haiku`) already meant the newest. A session running an older model keeps it, and a chat whose `/settings` → New sessions model was Sonnet 5 or Haiku 4.5 keeps starting sessions with that model until it picks another.
- **Long answers and the full log now come as .md files, which Telegram can show without another app.** When an answer is too long for one message, the full log that comes with it (`<session>_full_log.md`, also sent when a card had to hide rows), the copy for observer bots (`<session>_response.md`) and the full text of a long answer Claude gives while background agents still run (`<session>_answer.md`) used to be `.txt` files that opened in another app on a phone. The full log is now laid out as Markdown: each tool call on its own line with ✅, ❌ or ⏳, Claude's notes in between as quotes, then the agents and the final answer. When and where the files are sent is unchanged.
- **`aipager config` no longer asks for a default mode.** The first run asked "Default mode for new sessions" (Ask or Auto) and the edit menu had "Change default mode (Ask / Auto)", but nothing ever read the answer: `/new` always used `/settings` → New sessions. Both are gone, and the first run now ends with "New sessions start in Auto for owners and admins; change it in Telegram under /settings → New sessions." Nothing changes for your sessions. An existing `default_mode:` line in `aipager.yaml` is kept as it is and ignored. The first run now has 4 steps instead of 5.
- **Keyboard commands and templates say which session they went to.** Tapping Clear, Compact or another command, or a template, now replies with the session it was sent to, for example "🧹 /clear sent to x1" or "📝 Continue sent to x1". A model switch already named it.
- **The `admin` role can now do what an admin should.** An `admin` was refused everything aipager calls an admin feature: they were told "Auto mode needs an admin", got Ask for new sessions, could not resume a session in Auto, change a group's `/settings`, run `/update` or install the voice extra, while `/whoami` said admin. In a group set up with `aipager config` nobody could do these things, because the setup did not offer `owner` for group members, and an install that `aipager` moved from its old config made you `admin` and took them away. An admin can now do everything an owner can in Telegram and the Mini App. Two things stay with the owner: changing members and roles (only `aipager config` on the machine does that), and bypassing the safety floor (aipager's config and bot token, Claude Code's credentials, aipager's control files). A role in `policy.yaml` can get the same with the new `can_manage: true`, and `/whoami` shows it. When you add a group, `aipager config` now offers you as its first member with the owner role, and offers owner for other members with a warning. Refusals say what is needed: "Only an admin can update aipager." An install with only your own DM, where you are the owner, sees no change.
- **No more long dashes in what aipager shows you.** Chat messages, toasts, buttons, `/settings`, the Mini App, and `aipager` command output use a plain "-" or parentheses instead of an em dash: `Busy - try again in a moment`, `backend (5m ago)` in the resume picker, `still working (quiet for 10 min)`.
- **`/status`, `/start`, `/help`, the menu and the keyboard are easier to use.** `/status` is a list you can act on: each session says what it is doing in words, `✍️` marks where your messages go, and every session has buttons to talk to it, stop it, answer it, or open its ⋮ menu; ended sessions wait behind one `⚫ Ended` button. `/start` is a home screen for this chat (it used to list every chat's sessions) with New, Resume and Settings, and `/help` is a short guide. The `/` menu shows your sessions first, then the commands you use most; the rare ones still work when typed. The keyboard's `kill` is now `new`, and ending a session is in the ⋮ menu (`⏹ End session`).
- **You can see where your message goes.** With more than one session in a chat, the pinned bar says `✍️ Messages go to jim`. Switching with `/<label>` now answers `✍️ Now talking to jim · 💤 idle · 🤖 Auto` and "Send a message and it goes to jim." (with Answer when it is waiting for you, and ⋮ More for its menu) instead of a table of stats, which stays in `/status`.
- **Switching Ask or Auto happens in one message.** Tapping the switch on the `/mode` card turns that same message into the confirm (or the Stop task & switch question on a busy session), then into "Switching…", and ends as the card for the new mode with the opposite switch. Cancel and Not now bring the card back. A second message no longer leaves the old card behind with a button pointing the wrong way. Typed `/mode ask` and `/mode auto` reply once and end in the same card.
- **Commands that act on a session follow one rule.** `/stop`, `/mode`, `/kill`, `/restart`, `/rename`, `/delete` and `/diff` take a session name (`/stop x1`, `/restart x1`). Sent bare, each acts on the one session it can mean, and asks with a picker when there are several: the session your messages go to comes first, marked ✍️, and every picker has a Cancel. Picking a session leads to the same card as typing its name. `/stop` stops whichever session of this chat is working, even if your messages go to another one, and says `Nothing is running.` when none is. `/perms` is now `/mode`: it shows the mode (`x1 is 🤖 Auto.`) with a button to switch, instead of switching without saying, and `/mode ask`, `/mode auto` or `/mode x1 ask` switch straight away; only going to Auto needs an admin. `/perms` still works. `/kill` now says End (`⏹ End x1? Claude stops and the session closes.`) and lists only this chat's sessions (it used to list every chat's). An End, Restart, Stop or mode switch button tapped after the session started new work, ended or was resumed is refused, and so is one for a session of the same name started since; the old `/kill` and Restart confirm buttons still in a chat now answer that they are out of date. `mode` is now a reserved session name: for a session you already named `mode`, `/mode` runs the new command, so reach that session from the keyboard or `/rename` it.
- **Starting a session is one simple step.** `/new x1` and `/new` followed by `x1` now behave the same: the name starts the session at once, and anything after the name is sent as its first message (`/new x1 fix the tests`, or `/new` then `x1 fix the tests`). There is no mode question, summary or Confirm step any more. New sessions start in Auto mode for an admin (Ask for everyone else), and `/settings` has a new New sessions page for the mode, model and folder `/new` uses. The card that asks for the name shows those settings with buttons to change them for this session, and every way of starting ends in the same Ready card, which says your next message goes to the new session and has one-tap buttons to switch to Ask or Auto and to change the model. A name that is already in use offers Resume, Replace or Cancel however `/new` was typed, and Replace now starts the fresh session with the same folder, model and mode. Only the person who sent `/new` can use that card. The name card only ever takes your next message as the name: the moment you do anything else in the chat (send a photo, a command such as `/stop`, a reply to another message, a keyboard template, or tap another button, here or in the Mini App) it is handled as usual and the card closes, so that message and the next one go to your session. Looking around (`/status`, `/settings`, the keyboard's menus) leaves the card open.

## [0.7.20] - 2026-09-26

### Fixed
- **`/update` no longer offers to update an aipager installed from a local folder.** Such an install (`pipx install /path/to/aipager`) is upgraded from that folder, not from PyPI, so the update could only reinstall the same code, or fail once the folder was gone. The check now says "can't update from here: it was installed from a local folder; update it from that folder". Update failure messages also use plain punctuation now.
- **No stack trace when two turns end back to back.** If a tool-less turn's card was being removed just as the next turn started, closing that card logged a `TypeError`. It is now treated as already gone.

## [0.7.19] - 2026-09-26

### Fixed
- **An aipager update restarts when it says it will.** The restart after an update (and the voice extra's **Restart daemon now**) was a 5 s systemd timer that systemd was free to fire up to a minute late, and did (44 s). It now fires within a second of its delay.

### Changed
- **One message for an aipager update, with no countdown.** The status message now reads `⏳ aipager 0.7.17 → 0.7.18 installed, restarting…` (or `…installed, restarting when the current turn ends` while a turn is still running), and after the restart the new daemon edits that same message into `✅ aipager updated 0.7.17 → 0.7.18, 2 sessions re-adopted` instead of posting a second one. If that message was deleted or can no longer be edited, the outcome is posted as a new message, as before. Updating only Claude Code is unchanged.
- **The Mini App shows the restart instead of "reopen in a minute".** After an aipager update, **Settings → Updates** shows a turning lantern reading "Restarting aipager…", waits out the seconds the daemon is down, and ends on "Updated to 0.7.18, 2 sessions re-adopted." After about 2 minutes without an answer it says "Still restarting, reopen the app in a moment." With aipager's own tunnel (a new address on every restart), the open page cannot reach the new daemon, so it says "aipager restarted, reopen the app once the chat says it is updated" with a **Close the app** button. A page open for more than 5 minutes can no longer sign in, and says "Reopen the app to see the update's result."

## [0.7.18] - 2026-09-25

### Changed
- **The Mini App is redesigned as "Lanterns".** Every session reads at a glance as a light: a session that needs you is an amber beacon, a working one a lit lantern with a soft breath, a resting one a steady lantern, and a finished one an unlit lantern on a collapsible "Finished" shelf. Each lantern carries a context ring (its fuel gauge), with model and cost as quiet small print, and the Sessions tab opens with one sentence such as "1 needs you, 2 working, 3 resting" over what has been spent. Polls no longer rebuild the page: a poll that changes nothing touches nothing, tiles keep their place and focus, and a reorder glides. The session page has a live header (context ring, "Working for 3m 12s", a one-tap **Stop** or **Resume**), a strip of the last few tool calls, the latest reply with code shown as code, and tidy settings. The new-session form is a guided card with **Recent** folder chips (from your sessions, newest first) and **Suggested** model chips. Telegram's own main button carries **Start session**, the page follows Telegram's theme live, and a downward swipe no longer closes the form. Motion stops when the phone asks for reduced motion. Server messages shared with the chat keep their wording there and show a plain "-" in the app.
- **Answer a waiting prompt from the Mini App.** Sessions that need you sit in a **Needs you** tray at the top of the Sessions tab and on their own page, with the prompt and an **Answer in chat** button. It re-sends the prompt with its buttons to the bottom of the chat, exactly like the pinned bar's **Answer** button, so you answer it there. With one session waiting the app closes onto the chat; with several it stays open. Only members who can prompt the session can use it, and a copy tapped after the prompt changed says "already answered".

### Fixed
- **No more 👀 blinking into 👍.** A prompt sent to an idle session showed 👀 and then, a moment later, 👍. A reaction now waits about a second before it is sent, and if a newer one for the same message arrives in that time, only the newer one goes out (one call instead of two).

## [0.7.17] - 2026-09-25

### Changed
- **One "Check for updates" button, then one "Update" button.** `/update` and the Mini App's **Settings → Updates** no longer show three update buttons all the time. They start with one button, **🔄 Check for updates**, and look nothing up until you tap it (opening Settings no longer queries PyPI or the Claude Code release channel). The check shows one line per product, `aipager 0.7.15 → 0.7.16`, `aipager 0.7.15 (up to date)` or `Claude Code 2.1.282 (couldn't check)`, and then ONE button that updates only what has an update: **Update aipager**, **Update Claude Code** or **Update both**. If nothing is newer it says "Everything is up to date." with a small **Check again**. The restart note appears only when an aipager update is offered, and the install source is small print. The update itself is unchanged (one update at a time, admin only, restart once no turn is running, running sessions keep the old Claude Code until restarted). Buttons from an older `/update` message answer "This menu is out of date, send /update again" and do nothing. See [commands → Update](docs/commands.md#update).

## [0.7.16] - 2026-09-25

### Changed
- **Plainer punctuation on the pinned bar and the agents line.** A session's state is in parentheses and a normal dash replaces the long one: `backend (working)`, `frontend (working, 3 agents running)`, `⏳ jim needs you - Bash: make deploy`, `⏸ card updates paused (hourly limit)`, and on an answer `⏳ 1 agent still running (pipeline-runner) - results will follow here`, later `✅ pipeline-runner done (6m)`.

## [0.7.15] - 2026-09-24

### Fixed
- **`aipager service install` works outside an interactive shell.** Run
  from a systemd timer, cron or a script with a bare `PATH`, it stopped
  with "aipager not on PATH". It now falls back to the `aipager` that is
  running, then `~/.local/bin/aipager`, then the one beside its Python.
- **A prompt sent during a Telegram flood ban now gets its busy card
  after the ban.** Since 0.7.13 no request reaches a banned chat, but the
  refused card was then dropped, so the turn ran with no card even when
  the ban lifted a minute in. The card is now held and sent once the ban
  has lifted and the chat can afford it, if the turn is still running.
  If the turn finished during the ban, only its answer arrives. The same
  applies to the late card of a turn Claude woke itself for. A prompt
  sent in the minutes after a ban no longer logs a stack trace for its
  refused card either.
- **🔄 Retry during a ban no longer half-applies.** It used to send the
  prompt to Claude while the error message and its Retry button stayed,
  so tapping it again after the ban sent the prompt twice. During a ban
  the tap now does nothing, and you can tap it again once the ban lifts.
- **The keyboard is no longer lost to a ban.** A main keyboard the ban
  refused, including the one a restart during a ban sends, is sent once
  the ban lifts, after the held answers. See
  [troubleshooting → flood control](docs/troubleshooting.md#the-bot-went-quiet-flood-control).

## [0.7.14] - 2026-09-24

### Added
- **Say when a turn ends with background agents still running.** An
  answer that goes out while agents Claude launched in the background are
  still working ends with `⏳ 1 agent still running — pipeline-runner ·
  results will follow here` (every layout, and the one-message answer of
  a tool-less turn). When they have all finished, that line is edited
  once, silently, to `✅ pipeline-runner — done (6m)` or `✅ 2 agents done
  (6m)`. Each answer that carried the line gets that edit. An agent that
  stopped with background work of its own still running counts as
  running when Claude's notification for it starts a turn (one taken
  mid-turn is not seen, and its line may read done early). That is how a `/deliver` pipeline's answer read "Finished"
  while its test run went on. An agent that is silent for 30 minutes, or a
  daemon restart, leaves the line as sent rather than claiming it is done.
  The pinned status bar says
  `· ⏳ 1 agent running` on the session's line. See [commands → idle
  responses](docs/commands.md#agents-still-running-when-the-answer-goes-out).
- **A pinned "needs you" status bar in every chat.** Each chat aipager
  talks in — your DM and every group scope, on every install — gets one
  pinned message listing that chat's sessions. Its first line, the one
  Telegram shows in the bar at the top of the chat, says what most needs
  you: `⏳ jim needs you — Bash: make deploy` (with `(+N more)`), else
  the counts, `⚙️ 2 working · 1 idle`; with one live session it is the
  whole bar, `⚙️ jim — working` or `💤 jim — idle`. Every session is
  named once, never in both the first line and the list below it
  (Telegram's pinned preview shows all the lines joined). A `🐢` or `⏸` line below
  it says when the chat is in slow mode after a Telegram warning or has
  paused card updates (for the hourly limit or the rate limit). **Answer &lt;label&gt;** buttons (up
  to three) send a waiting session's prompt again at the bottom of the
  chat, with its answer buttons ("already answered" if it was; a copy
  never answers a later prompt, and after a restart any stale copy is
  refused with "this prompt has expired"), and
  **📱 App** opens the Mini App in your DM. In a group where the bot may
  not pin, the message is deleted and the group gets no bar until the
  daemon restarts; a bar you delete is re-created at most once an hour.
  See [commands → the pinned status bar](docs/commands.md#the-pinned-status-bar).
- **Switch a running session's model without going to the terminal.**
  A live session's page in the Mini App has a **Model** control. It
  shows the model the session reports and offers the same list as the
  launch picker. Picking one types `/model <name>` into that session.
  The control reads *switching…* until the session's statusline reports
  the new model, and *not confirmed — check the session* if nothing
  changes within 15 seconds. The chat's `🔄` reply to a Models-keyboard
  switch now changes the same way to show the model the session reports.
  Claude Code usually asks "Switch model?" in the terminal before a
  switch, because the next reply has to re-read the whole conversation.
  With Claude Code 2.1.251 or later, aipager's new `PreModelSwitch` hook
  approves a switch that aipager itself typed, so that question is not
  asked. Every other switch, including your own `/model` in the
  terminal, still asks as before. With an older Claude Code, or if the
  question appears anyway, the switch shows as not confirmed. Another
  switch of that session is then refused for a minute, or until the
  session reports a new model, so that it is not typed into the open
  question. See
  [docs/commands.md](docs/commands.md#switching-a-running-sessions-model)
  and [docs/hooks.md](docs/hooks.md#premodelswitch).
- **A `PreModelSwitch` hook entry.** It is added to
  `~/.claude/settings.json` on the next daemon start (and by
  `aipager config`), with a 5-second timeout. Claude Code 2.1.101 and
  later ignore hook events they don't know, so older versions are
  unaffected.
- **The model list is current and shared.** The Models keyboard, the
  Mini App launch picker and the new session picker now read one list.
  It has the aliases `sonnet`, `opus`, `haiku`, `fable` and `opusplan`,
  plus the pinned `claude-opus-5-5`, `claude-opus-5-5[1m]` (1M context),
  `claude-sonnet-5`, `claude-fable-5-1` and `claude-haiku-4-5`.
  A `models` section in `keyboard.json` still replaces it. A model
  name typed into the launch picker may now end in `[1m]`.
- **`/update`: update aipager and Claude Code from Telegram (admin only).**
  It shows the running and latest aipager (PyPI) and Claude Code versions,
  how aipager was installed, and whether the daemon can restart itself,
  then offers **Update Claude Code**, **Update aipager**, **Both** and
  **Cancel**. A lookup that fails shows "unknown", never an error.
  - *Claude Code* runs `claude update` (absolute path, 5 min timeout) and
    reports the new version. Running sessions keep the old version until
    you restart them; the reply lists them and restarts none.
  - *aipager* first waits until no session is running a turn, holds a
    busy card, a background agent, an open permission prompt or an
    undelivered held answer (**Restart now** skips the wait; after 10 min
    it asks again). It then upgrades through the installer that owns the
    running daemon, checks the new version imports, and schedules a
    detached `systemctl --user restart aipager.service` 5 s later. The new
    daemon posts `✅ aipager updated A → B, N sessions re-adopted`.
  - Only the admin may use it, and in personal mode only the operator.
    One update runs at a time, across Telegram, the Mini App and the CLI,
    including the seconds while a restart is pending. If the restart never
    happens, the daemon cancels the pending restart after two minutes and
    tells you to restart it yourself.
  - A timed-out upgrade warns that the install may be partial and gives
    the reinstall command. Installer output is shown only in private
    chats. If the daemon shuts down mid-install, the installer is stopped
    after 3 s rather than left running, and the next daemon tells you the
    update was interrupted. Once a shutdown has begun, no update starts
    and no restart is scheduled, so `aipager service stop` during an
    update stays stopped; an update that finished installing is announced
    by the next start. The update's part of the shutdown takes at most
    8 s, well inside systemd's 15 s stop timeout.
- **Mini App → Settings → Updates**, for the admin: the same versions and
  buttons, driving the same update job the chat shows.

### Changed
- **An answer written while background agents run goes out at once.**
  When Claude's turn ends with agents it launched still running, its
  answer is sent right away as its own message — the one the terminal
  already shows — ending with the `⏳ … still running` line, instead of
  being held until the agents finish and merged into one combined
  message. The busy card stays above it as the job's status with its
  **Stop** button, in every layout. The agents' results arrive later as a
  new message, and an answer already sent is never sent again (a daemon
  restart included). The reply guidance aipager adds to every Telegram
  prompt now tells Claude its reply is delivered now and the agents'
  results follow separately. See [commands → idle
  responses](docs/commands.md#agents-still-running-when-the-answer-goes-out).
- **A long turn's busy card refreshes less often, and says so in its
  counter.** From 2 / 10 / 60 minutes into a turn the card is edited at
  most every 10 / 30 / 60 seconds, and its elapsed counter — on the status
  line, the live agent rows and the waiting line — switches from seconds
  to minutes (`23m`) and then hours (`1h 23m`), so a slow card never looks
  frozen. A new tool row or sentence waits for the next refresh; a state
  change (working ↔ waiting on a background agent) still shows at once,
  at most once every 10 seconds. In the first two minutes the card keeps
  its pace, less the typing bubble's share (see above), and the finished
  card is unchanged. Every path that edits a card follows it,
  including the hook-driven edits for tool calls and subagent events, and
  the stale-card watchdog no longer forces a refresh on a card that is on
  schedule. A four-hour turn's card used to be edited every few seconds
  for all four hours. New `/settings` toggle **⏱ Long-turn card updates**
  (on by default; per session from the Mini App or 👤 Per-session
  preferences) keeps the old pace for the whole turn.
- **The pinned status message is now a "needs you" bar, and it is edited
  a few times an hour, not on every hook.** It used to exist only on
  single-chat installs without `aipager.yaml`, headed by whichever session
  sent the last hook, with model, cost and context % on every line: two
  sessions working at once made it the chat's biggest caller. It now
  carries no clock, cost, context % or model, is refreshed on state
  changes (a session working, waiting, idle, gone or new, a prompt shown
  or answered, a flood regime entered or left) instead of hooks, and is
  edited only when what it shows changed — at most once every 30 s per
  chat (`PINNED_MIN_EDIT_GAP`), with a change inside that gap shown when
  it ends, never lost, and never while the chat is flood-muted. Replayed
  over the 2026-09-23 timeline (two sessions streaming for 3 h 24 min) it
  made 20 edits, one per state change, 14 in its busiest hour.
  `PINNED_REFRESH_INTERVAL` and `PINNED_REFRESH_BUSY_INTERVAL` are gone.
- **`aipager status` and `aipager doctor` show each chat's long-run
  state**: `Telegram chat 123: rate 0.25/s (ceiling 0.50/s), 212/1200
  calls in the last hour (as of 18s ago), 7/30 in the last minute —
  warning regime, 5h 52m left (1 ban(s) in the last 7 days)`. The hour is
  read from `~/.claude/aipager-flood-state.json`, which the daemon now
  also rewrites at most once a minute while calls flow
  (`FLOOD_STATE_VOLUME_REFRESH_SECONDS`), so it is labelled with its age.
  The hour and the warning regime survive a restart like the rest of the
  file; the file keeps schema version 1 (every new field is additive), so
  an older `aipager status` still reads it. `status --json` carries
  `hourly_used`, `hourly_budget`, `hourly_age`, `warning_remaining`,
  `bans_7d` and `ceiling` per chat; `bans_today` is still the 24-hour
  count. A file written before this release has no hour, and the line
  shows none (`hourly_budget` is `null`) rather than a "0/1200" it never
  measured; a warning regime is never shown longer than the six hours the
  daemon itself would hold.
- **A turn that ran no tools no longer leaves a bare Done card next to
  its answer.** In the card layout the finished card is the turn's
  timeline; a turn with nothing on it (no tool call, no agent, no
  commentary besides the answer) used to keep a card reading only
  `✅ name · Done · Ns` directly above an answer. It is now one message:
  the answer, opening with `💬 name · Finished (Ns)`, sent as a normal
  notifying message, with the busy card deleted once the answer is out —
  two Telegram calls instead of three, which matters on a chat held to
  one call every 20 s. Turns with tool rows, a turn with no new answer
  text, and the merged and replace layouts are unchanged; long answers,
  attachments and answers held during a flood ban work as before.
- **A turn Claude wakes itself for only gets a busy card if it does
  something.** When a background agent's `<task-notification>` starts a
  fresh turn, the card now waits for that turn's first tool call or
  15 s, whichever comes first; a wake-up that just says "nothing new"
  arrives as its answer alone. The "typing…" indicator still shows
  while it runs, and nothing is suppressed — the answer is always
  delivered. Turns you start keep their card at once.
- **The reaction on your message now says where it is.** 👀 means
  aipager handed it to the session but Claude has not taken it yet; 👍
  means Claude took it — the way Claude Code's own queued prompt turns
  from grey to white. A message sent while a turn runs used to get 👍
  the moment Claude merely *queued* it; it now stays 👀 until Claude
  folds it into the running turn, hands it to a background agent, or
  starts the next turn with it.
- **A message that will never be taken gets 🤷** instead of keeping 👀
  forever: a held message dropped by `/stop`, `/clearqueue` or `/kill`,
  or one that could not be sent on release; a message or command still
  waiting when `/stop`, `/clearqueue`, `/kill` or the session ending (not
  `/clear` or `/resume`) dropped it — for a message Claude had already
  queued, only while aipager can see that queue (the live transcript
  scan is running and no background job is waiting); or a prompt Claude
  Code refused outright. One teardown marks at most the ten newest
  messages it drops; the rest keep 👀.
- **Claude Code commands get 👌 once they have run.** A command button
  tapped while the session is idle is 👌 at once: Claude Code runs it on
  Enter, and a local command such as `/model` fires no hook that could
  say so later. Tapped while a turn runs (not `/model`, which is refused
  until the turn ends), it is 👀 until that turn ends —
  normally, as a background job's interim stop, or on an API error — and
  then 👌; dropped before that by `/stop`, `/clearqueue`, `/kill` or the
  session ending, it never ran: 🤷. When Claude Code queues it as a
  prompt instead, it follows the 👀 → 👍 lifecycle. A command sent as a
  prompt that gets no hook within 8 s ends on 👌 rather than 🤷: a
  built-in may have opened a dialog or run locally.
- A reaction only moves forward, so a message costs at most three
  reaction calls, each sent once; one that falls inside a flood mute is
  skipped, not replayed.
- **Escape in the terminal no longer leaves a phantom turn** while the
  live transcript scan is running. A message Escape pulled out of
  Claude's queue was still treated as the next turn's prompt: a card
  appeared for a turn that never ran. It keeps its 👀, since it may be
  sent again from the terminal.
- **A model switch from the chat's Models keyboard is refused unless the
  session is idle.** Claude Code runs `/model` mid-turn rather than after
  the turn, so a switch sent while the session was working used to change
  the model under the running turn. A switch sent while a prompt was open
  used to be held and typed in later. Both now get a reply saying why,
  with the same wording the Mini App uses. In team mode, a switch sent
  while another member's message is still waiting is refused too,
  instead of being queued.
- **The service unit now sets `KillMode=process`**, so restarting or
  stopping the daemon no longer kills the Claude sessions it launched.
  **Re-run `aipager service install`** to pick it up: until you do,
  `/update` installs the new version but will not restart the daemon for
  you, and says why. systemd logs "left-over process" lines for those
  sessions on a restart; that is expected.
- The voice extra's **Restart daemon now** button schedules a detached
  restart instead of restarting the daemon from inside itself, and refuses
  (with the fix) while the unit would still kill sessions, and while an
  update is running or waiting to restart. A daemon started
  by hand no longer goes through `systemctl` just because a unit file
  exists.
- `update` is now a reserved session name, like the other commands.

### Fixed
- **Mini App settings: choosing an option did nothing (broken since 0.7.0).**
  Every tap on a chat-wide setting in the Settings tab failed before the
  save request was sent, so nothing was stored. Taps save again, and a
  save that fails puts the previous value back on screen.
- **A restart no longer re-posts the answer you already got.** If the
  daemon restarted in the minute after a turn finished, Claude Code's
  "waiting for your input" nudge reached the new daemon, which posted
  the same answer a second time (without its duration). aipager now
  remembers across a restart which answers reached the chat. If the
  restart falls in that minute, an answer that never reached the chat
  (for example, a send the restart cut off, a failed send, or one held
  back while the chat was flood-muted) is delivered then, once.
- **Button taps show their messages again.** Every tap on an inline
  button was acknowledged with an empty answer before its handler ran, and
  Telegram accepts only one answer per tap, so the handler's own message
  ("Session not found", "That task already finished — …", "Killing jim…",
  "already answered", …; about 80 of them) was refused and never shown.
  The handler now answers first, with its message; the empty
  acknowledgement goes out only when nothing answered, at the latest one
  second after the tap (`CALLBACK_ACK_BOUND`), so the button's spinner
  still never hangs. A message a slow handler sends after that second is
  dropped.
- **A chat can no longer be banned for long-run volume that every
  short window allowed.** On 2026-09-23 two sessions streamed into one DM
  for 3 h 23 min — about 57 calls a minute, under the 1-per-second and
  30-per-minute limits the whole time — and Telegram answered with a
  straight 7-hour ban and no warning first. Every chat now also has a
  rolling **hour**: at most `FLOOD_HOURLY_MAX` (1200) calls in any 60
  minutes, of which the last `FLOOD_HOURLY_ESSENTIAL_RESERVE` (120) are
  kept for answers, replies and prompts. The card and the typing bubble
  stop at 1080 and the chat enters minimal mode until the hour frees to
  864; answers are never refused by the hour. The same timeline, replayed
  against the real daemon code with both sessions streaming at once:
  under 800 calls in the busiest hour and about 1,900 in total, where the
  old code is modelled at ~11,500. The typing bubble is never dark and
  minimal mode is never entered.
- **The "typing…" bubble is sent once per chat, and it is budgeted
  again.** It ran one loop per working session, outside every budget: two
  sessions in one DM sent it twice every 4.5 seconds, ~5,400 uncounted
  calls in the incident window, until Telegram rate-limited the bubble
  itself. Now one loop per chat sends it, as the lowest thing the chat
  sends. Typing… shows from the start of every turn; a young card
  refreshes slightly slower to make room: the bubble's share of the chat
  is set aside before the cards divide the rest, so in a DM a card in its
  first two minutes refreshes about every 4.8 seconds instead of 2.2, and
  the two together stay inside the chat's limits. Like the card, the
  bubble slows as the turn gets older — on the age of the chat's oldest
  working turn: every 4.5 s for ten minutes, then every 15 s
  (`TYPING_AGE_TIER2_INTERVAL`, and `TYPING_AGE_TIER3_INTERVAL` past an
  hour), so on a long turn it flickers rather than using up the hour and
  going dark for forty minutes; the
  **⏱ Long-turn card updates** toggle off keeps it at 4.5 s. It never takes a token
  a card edit needs, it is the first thing dropped at 75 % of the hour,
  and a 429 on it blocks only the bubble for as long as Telegram asked. A
  **ban** on the bubble now mutes the chat, and so does a ban answered to
  any other call to the chat: a plain edit, a pin or the pinned status
  message used to lower the chat's rate without muting it. The next
  answer is held and delivered when the ban lifts instead of being sent
  into it. That includes an answer that was already waiting its turn
  when the ban arrived: every call is checked against the ban again at
  the moment it is sent, whatever call the ban was answered to.
- **A 429 is a warning worth hours, not minutes.** Any 429 — the typing
  bubble's included — now starts a six-hour warning regime
  (`FLOOD_WARNING_HOURS`): the chat's rate may not climb past 0.5 calls/s
  (`FLOOD_WARNED_CEILING`) and earns rate back slowly. A 429 used to be
  forgiven in about five minutes; the incident's only warning came 3 h 23
  min before its ban.
- **Bans are remembered for a week, and each one counts.** For
  `FLOOD_BAN_MEMORY_DAYS` (7) after a ban, a chat's rate ceiling and its
  hourly budget are divided by one plus the number of bans in that week —
  one ban halves both, two third them. The memory used to be 24 hours and
  only halved the ceiling: the chat banned on 2026-09-23 had been banned
  four days earlier, and that ban no longer counted.
- **The Mini App's "Last message" shows a live session's actual latest
  reply.** It used to render the snapshot taken when a session last went
  away — kept after the session came back and persisted across restarts —
  so a healthy session could show a week-old
  `Please run /login · API Error: 401 …`. A live session's last message
  now comes from its transcript (a tail read, re-done only when the file
  changes); a finished session still shows its snapshot. A stale snapshot
  already saved on a live session is dropped on upgrade, and one is
  cleared whenever a session comes back.
- **API errors are never shown as a session's last reply.** Claude Code
  records a failed request (expired login, rate limit, server error), and
  a turn that produced no text ("No response requested."), as synthetic
  assistant messages. The Mini App, the `/resume` picker, the post-resume
  recap and the `/new` "previously used" prompt now skip both and show
  the real reply before them. The error card for a failed turn is
  unchanged.
- A session closed with `/exit` now shows its last reply in the Mini App
  too, instead of an empty "Last message".
- **Reactions on commands, `/stop` and voice notes appear again**
  (roadmap 8.33). They used ✅ and 🎙️, which Telegram does not allow as
  bot reactions, so every one failed silently. Voice notes now follow the
  👀 → 👍 lifecycle, commands the one above, and `/stop` is acknowledged
  with 👌. A test pins every emoji aipager reacts with against Telegram's
  list.
- **`/clearqueue` and `/stop` see messages Claude has queued.** A message
  sent while a turn ran was invisible to both once Claude queued it:
  `/clearqueue` answered that nothing was queued and left it to run as
  the next turn, and `/stop` left it in Claude's input box, where it was
  sent along with your next prompt. Both now count it and wipe it — only
  while aipager can see Claude's queue, as above, so a message Claude
  already took is never mistaken for a queued one and an Escape never
  lands on an empty queue, where it would interrupt the running turn.
- **"Session ended" notices name the real reason.** Claude Code reports
  it as `reason`; aipager read a field SessionEnd never carries, so every
  exit said "exited". `/clear` now reads "cleared", `/resume` "switched to
  another conversation", a logout "logged out"; any other exit (Claude
  Code's default reason, which a plain signal also gets) says "exited".
  The session aipager's own `/kill` just ended gets no second notice after
  "💀 Killed".
- **`aipager update` works outside an interactive shell.** It finds the
  installer that owns the running aipager from the interpreter itself
  (pipx, uv, Homebrew, or a pip venv you own) instead of asking whichever
  `uv`/`pipx`/`brew` happens to be on `PATH`, runs it by absolute path
  (so `~/.local/bin` missing from `PATH` no longer breaks it), stops it
  after 10 minutes, and prints how to restart the daemon. It refuses
  editable, Nix, Snap, system-package, container and other users' installs
  instead of guessing.

## [0.7.13] - 2026-09-16

### Fixed
- **No Bot API call can reach a flood-banned chat any more, by any path.**
  Enforcement moved into `BudgetRateLimiter.process_request` — the one
  chokepoint every outbound call already passes through, and which until
  now did not know bans existed (`grep -c MUTE aipager/bot/flood_budget.py`
  was 0). The mute previously lived in 22 checks scattered across five
  files, and on 2026-09-15 a single forgotten site (`animation.send_busy`,
  which creates the busy card) put a user's prompt straight into an active
  ban: three bans followed in one day, escalating `retry_after`
  1283 → 312 → **34212 s (9.5 hours)**, with 3, then 5, then 9 requests
  fired into each. A new send site now inherits the gate instead of having
  to remember it, and four static sweeps fail the build for one that
  slips through — they cover `aipager/miniapp/` as well as `aipager/bot/`,
  and `delete_message` and `send_chat_action` as well as the nine method
  names the old sweep knew.
- **No answer is lost to a ban.** An answer a mute refuses is held and
  delivered once the ban lifts, within one 2-second tick, prefixed with
  `⏳ delivered late (held N min during a Telegram rate limit)`. Five
  answers were dropped on 2026-09-15, each leaving one log line and
  nothing else. There is still no plain-text fallback into a ban — that
  was never the problem — but "cannot send now" no longer means "cannot
  send". A ban lasting hours spans several turns, so **every** turn's
  answer is kept, in order, not just the newest: a second answer from the
  same session no longer replaces the first. If one ever has to be
  dropped — more than 20 waiting for one chat, or one older than 24 hours
  — that is a warning in the log naming what was lost, never silence. An
  answer whose rich delivery keeps failing after the ban has lifted goes
  out as plain text rather than being discarded.
- **A banned chat no longer comes back FASTER than it went in.** The
  earned rate is dropped and the ban counted the moment the ban is armed,
  and the muted hours are excluded from the "quiet time" that earns rate
  back. Previously nothing reached the rate controller while a chat was
  muted — that is what a mute is for — so it read the ban as one long
  quiet window and rewarded it: a chat entered a 21-minute ban at 0.5
  calls/s and left it at 1.0, the ceiling, with no ban recorded at all.
  Four bans left it pinned at the ceiling. A chat with a ban in the last
  24 hours is also held to half the normal ceiling, so recovering fully
  six hours after a 9.5-hour ban is no longer possible.
- **The busy-card watchdog stops fighting a muted chat.** A muted tick no
  longer kills its own animation task, so the watchdog no longer restarts
  it every 20 seconds for the length of the ban (348 restarts in 54
  minutes, against six actual refusals all day). One log line when
  suppression starts and one when it lifts.

### Changed
- **Each chat's send rate is now learned instead of assumed.** Telegram
  does not publish the limit that applies to a given bot — it depends on
  the account's recent history — so `TELEGRAM_PRIVATE_MAX_RATE` (1 call/s)
  becomes a *ceiling* rather than the sustained allowance it was. A chat
  starts at 0.5 calls/s, earns +0.1 per quiet minute, halves on a 429 and
  drops to 0.05 on a ban, climbing back over six hours afterwards.
- **Every chat now has a rolling volume cap**, not just groups: 30 calls
  per 60 s (groups keep their stricter 20). A private chat previously had
  none at all, so its 1/s bucket permitted 60 calls a minute indefinitely
  — which is what two busy sessions did for 45 minutes before the 9.5-hour
  ban. Busy cards are told about the cap and pace themselves under it, so
  a single card now refreshes every 2.2 s rather than 1.32 s.
- **Outbound calls are classified.** Busy cards, the typing bubble and the
  pinned dashboard are *ornaments*; reactions are *signals*; everything
  else — answers, replies, permission prompts — is *essential* and is
  never dropped. Below 0.2 calls/s a chat enters **minimal mode**:
  ornaments are suspended and the card shows one static
  `⏳ working — updates paused` line while answers keep flowing — sent
  once on the way in and once more when the card comes back, and sent as
  essential, because a card that freezes without saying why reads as a
  hung bot.
- **A flood ban survives a daemon restart.** The mute deadline is now
  wall-clock and is persisted, with each chat's earned rate and ban
  history, to `~/.claude/aipager-flood-state.json`. Previously a restart
  forgot everything and its own startup notice was the first request back
  into the ban. The file is treated as untrusted input: a truncated write,
  a hand edit or a value no writer of ours produces (`NaN`, infinity) is
  discarded with one warning and the daemon starts with conservative
  defaults, never with pacing switched off.
- `aipager status` (both renderers and `--json`, as `flood_chats`) and the
  `aipager daemon` row of `aipager doctor` now show each chat's earned
  rate, minimal mode, any mute deadline and bans in the last 24 h.
  `doctor` warns on minimal mode, so a paused card is never mistaken for a
  broken one. Volume against the rolling cap is shown only for about a
  minute after a flood event, and omitted rather than guessed after that:
  the figures come from a file written when something material changes,
  and a rolling window that has already rolled is worse than no number.
- **The 🚨 reaction on a dropped answer is gone**, correcting the promise
  made in 0.7.10 ("a dropped answer still gets its 🚨") and again in
  0.7.11. It was sent into the chat that had just been banned, on the
  theory that reactions ride a separate rate-limit bucket. They do — for
  *pacing*. Measured on 2026-09-15, a request into an active ban extends
  it whatever endpoint it names. Nothing is lost by removing it: the
  answer it used to flag is now held and delivered instead of dropped, so
  there is nothing left to signal. Button-tap toasts are withheld during a
  ban for the same reason.

## [0.7.12] - 2026-09-12

### Fixed
- The "typing…" indicator is back while a session is working. 0.7.11
  removed it to protect the busy cards' refresh rate, on the assumption
  that Telegram charges chat actions to the same per-chat budget as
  messages and edits. Measured against the live API, it does not: driven
  into a real rate limit that refused every card edit into a chat for ten
  seconds, `sendChatAction` answered every one of eleven calls made inside
  that window and the bubble stayed visible in the chat header throughout.
  So the bubble returns *outside* the budget — it never waits for a token,
  never spends one, and a rate limit on the indicator alone is logged once
  an hour and otherwise ignored. The cards keep exactly the cadence 0.7.11
  promised them (1.3 s for one session in a chat, 2.2 s for two, 3.3 s for
  three, 3.3 s in a group), because nothing about their pacing changed and
  no card edit waits for an indicator: the bubble is refreshed by a task of
  its own, so it neither borrows the card's schedule nor lends it anything.
  That refresh runs every `TYPING_INDICATOR_INTERVAL` seconds per working
  session (default 4.5, under the 5 seconds after which Telegram clears a
  typing status), only while
  the session is genuinely working — a session waiting on a background
  agent or on a permission prompt shows nothing — and never into a
  flood-muted chat. `0` disables it. This matters because the bubble is the
  one sign of a session working that shows in the chat list without
  opening the chat.

## [0.7.11] - 2026-09-12

### Fixed
- The answer no longer appears under a busy card that still reads
  "Processing". In the card layout the daemon already renders the
  finished card BEFORE it sends the answer, and always did — but both
  landed in the same second, and a phone draws a new message instantly
  while it draws an edit a beat later, so the card was seen to flip to
  Finished *after* the answer it belongs to had already arrived. The card
  reads as lagging or broken exactly when it is the record of how the
  answer was reached. The answer now follows the finished card by a short
  head start, measured FROM the card edit rather than added on top of it:
  building the answer text already spends part of it and only the
  remainder is ever waited out, so a turn with a long answer waits for
  nothing. `FINISH_CARD_GRACE_SECONDS` tunes it (seconds, default 0.8),
  and 0 restores the old same-second behaviour. Only the card layout is
  affected — `merged` puts the answer and the timeline in one message,
  and `replace` deletes the card.
- A subagent that works for more than an hour no longer gets dropped,
  with the card finalized as "Finished" while it is still running. The
  sweep that cleans up subagents whose stop event went missing judged
  them by AGE — anything over an hour was assumed dead, on the premise
  that real subagents finish in seconds. They don't: a `/ship`
  pipeline's developer stage routinely runs longer, and dropping it
  emptied the table that was the only evidence a background job was
  open, so the idle watchdog then took the lazily-written transcript's
  finished-looking tail for the end of the session and published
  "Finished (95m)" with every interim update merged — the card the
  operator reads as the result — 95 minutes into a run that was still
  going. Staleness is now judged by SILENCE instead: every hook event
  fired inside a subagent carries its id, so a working agent refreshes
  itself several times a minute, and an entry is dropped only after 30
  minutes with no event at all. Keeping the entry is what keeps the job
  open, so the idle watchdog and the "background agent lost" card both
  hold off for as long as the agent keeps talking. A genuinely missed
  stop event still clears — one silence window later, rather than the
  hour the age limit used to take. `AIPAGER_SUBAGENT_TTL` keeps working
  as a deprecated alias for the new `AIPAGER_SUBAGENT_SILENCE` (seconds,
  default 1800).
- The test suite no longer clamps its own address space. `notify_hook`
  and `statusline_notify` cap their subprocess at 1 GiB of `RLIMIT_AS`
  early in `main()` — correct for a hook, fatal for pytest:
  eight test files call those `main()` functions in-process, so the
  first one to run pinned the whole test process to that ceiling, and a
  hard limit can never be raised back. A full run ended at 99.99 % of
  the cap, so the next thread-stack `mmap` failed with `RuntimeError:
  can't start new thread`, reported against whichever unrelated test
  called `run_in_executor` next (usually `test_voice.py`) and getting
  likelier with every test added. An autouse fixture in
  `tests/conftest.py` now records the `setrlimit` call instead of
  applying it, so the cap still ships in the hook and CI's
  single-process run stops inheriting a phantom failure. Developer-only
  — no runtime behaviour changes.
- Telegram no longer flood-bans a busy chat. Private chats had no
  per-chat pacing at all — the rate limiter bucketed per chat only for
  groups — so two sessions streaming their busy cards into one DM put
  about 2.2 edits a second into a chat Telegram allows one a second, and
  every `429` that came back was retried on the very next tick. That
  earned 2,021 rate-limit errors in fourteen hours and then a 5.4-hour
  ban. Now every chat has its own budget of ~1 call a second with a small
  burst, and the busy cards of a chat share it: with N sessions working
  in one chat each card refreshes about every 1.1 × N seconds, and a card
  edit the chat cannot afford is skipped and retried on the next tick
  instead of queueing. Answers, replies and button responses keep a
  reserved token and are never skipped, and a card that has been skipped
  for two intervals is pushed through, so it can be slow but never
  freezes. A small `429` now defers that chat for exactly the time
  Telegram asked, retries the deferred send once, and slows that chat's
  cards until a quiet minute passes — one log line, no traceback, nothing
  muted and no answer lost. `aipager status` and `aipager doctor` show
  `Telegram flood backoff ×4 (chat …), last 429 12 s ago` while it lasts.
  A `retry_after` past `TELEGRAM_MAX_RETRY_AFTER` is still a ban and
  still mutes the chat exactly as before. Reactions still go out.
- A group or channel is now held to no more than 20 calls in *any* 60
  seconds, which is what Telegram's group limit actually means. It used
  to be counted as a refilling allowance of 20, which let a burst of 25
  through in the first minute.

### Changed
- A busy card no longer sends a "typing…" indicator, in any chat. The
  card itself is the progress display — it already shows the elapsed
  time and what Claude is doing — and the indicator was a second
  Telegram call on every tick of every session, i.e. half of the chat's
  whole budget. It was also the only thing standing between two sessions
  sharing a chat and the refresh rate this release promises them: with
  it, two streaming cards in one chat managed a refresh every 2.2 to 6.6
  seconds and half their edits were refused; without it, every refresh
  lands on 2.2 seconds exactly. In a group, where the budget is 20 calls
  a minute, the card went from 11 edits a minute with ten-second pauses
  to 18 evenly spaced.
- A card refresh the budget refuses is retried a second later instead of
  waiting out a whole interval. Sessions started together tick together,
  and a chat's small burst allowance admits only two of them at a time,
  so the third used to lose every round: three sessions in one chat got
  43 refreshes a minute with gaps up to ten seconds, and now get 56 at a
  flat 3.3 seconds each. A card can still never refresh faster than its
  interval.
- `STREAM_EDIT_INTERVAL` now defaults to `1.2` seconds (was `0.9`) and
  `BUSY_EDIT_INTERVAL` (`3.0`) became configurable from the environment
  like it. Values below the per-chat floor are harmless — the floor wins.

## [0.7.10] - 2026-09-10

### Fixed
- A Telegram flood ban no longer makes the bot look dead for hours. The
  rich-message sends (every finished answer and every busy-card edit)
  went out through their own HTTP client with no rate limiting at all,
  so a few chatty sessions in one chat could exceed Telegram's 20/min
  and earn a multi-hour `retry_after` — which was then treated as a
  30-second one: clamped, slept, retried, and re-sent as plain text,
  three fresh violations per message, each extending the ban. Every
  send now shares the one rate limiter, a `retry_after` past
  `TELEGRAM_MAX_RETRY_AFTER` ends the attempt after a single POST, and
  the chat is muted for exactly the time Telegram asked: nothing is
  retried or sent into the ban, other chats are unaffected, `aipager
  status` and `doctor` show "Telegram flood-muted until HH:MM", and the
  mute lifts on its own (a restart forgets it). Reactions still go out,
  so a dropped answer still gets its 🚨.
- Tapping the bot during a Telegram flood ban — commands, button taps,
  permission answers, the Stop button — no longer fires a reply into it.
  (A new prompt still opens its busy card; that is tracked separately.)
  The mute above covered the daemon's own sends; every reply a tap
  produced (`/status`, a kill confirmation, a `/new` wizard step, a
  `/perms` prompt, `/diff`'s file, the pinned status line, the audit
  notices, the settings menu's Close, and the busy card's own edits)
  still made one attempt, and each attempt was a fresh violation that
  made the ban longer. They now go through one seam that skips the send
  while the chat is muted and resumes when it lifts, and a keyboard held
  back by a mute is sent by the next trigger after the ban rather than
  lost. The button toast and the 🚨 reaction, which Telegram meters
  separately, still answer, so a *button* tap is never silent — but a
  typed command during a mute now does nothing at all until it lifts.
- The Mini App could come up as a dead page saying "Open this page from
  the Telegram app to sign in" on a phone that could load the page but
  not `telegram.org`, where its one third-party script lived. The daemon
  now fetches that script itself — once at startup, cached under the
  aipager data dir, refreshed in the background at most once a day — and
  serves it from the Mini App's own origin, so the page needs exactly one
  reachable host: the one that already delivered it. If the daemon has no
  copy yet, the page loads the script from `telegram.org` as it always
  did, so the worst case is unchanged.

## [0.7.9] - 2026-09-09

### Fixed
- A session resumed at the exact moment it aged out of the registry could
  come back with its working directory, chat and permission mode lost —
  and its replies routed nowhere — while still reporting "Resumed". The
  ageing sweep now leaves a session alone while its resume is in flight,
  and releases it again however that resume ends.
- The same corruption was reachable through three other doors, two of them
  a plain button tap: the gone-history count cap could evict a session
  mid-resume, and `/kill`, the Mini App's Delete and the chat's Delete
  button all removed one because it still looked gone. The cap now skips a
  session that is coming back, and the three delete/kill paths refuse with
  "being resumed right now — try again in a moment" instead of silently
  succeeding and breaking the resume.

## [0.7.8] - 2026-09-06

### Added
- An opt-in live-daemon e2e module, `tests/e2e/test_e2e_live_daemon.py`,
  that drives a throwaway session through the running daemon and the
  Mini App (prompt round trip, subagent hooks and cost, diff route and
  auth gate, the waiting reminder, a restart mid-answer, the kill route)
  with the daemon journal as the oracle. Gated on `AIPAGER_E2E_LIVE=1`
  because it posts to the operator's chat.

### Changed
- The AUR recipe is current again (0.7.7, built and linted on Arch in a
  container) and a workflow now publishes it to the AUR on every release
  tag once the publisher key is configured.
- The snap is built in CI on release tags and recipe changes, and
  released to the Snap Store on tags once the store credential is
  configured; the recipe now installs Claude Code with the build
  environment's npm (the staged node could not load its own library).
- Sessions that ended more than 14 days ago now drop out of the registry
  (and the `/resume` picker) on their own, at daemon start and on the
  monitor's tick, instead of accumulating until the 50-entry cap pushed
  them out; `GONE_SESSION_MAX_AGE_DAYS` tunes the age, `0` disables it.

### Fixed
- The test suite no longer depends on a chat id found on the developer's
  disk: a fresh checkout (CI) saw an empty `CHAT_ID`, sixteen card tests
  died in `int("")`, and the `test` workflow had been red on every push
  since before 0.7.6. Every test now runs against the same pinned chat.

## [0.7.7] - 2026-09-06

### Added
- The daemon journal now records every turn-boundary hook as it
  arrives (prompt submit, stop, agent stop, queue pick-up) with the
  session's state at that moment, and says when a stop lands on a
  session that is already idle — enough to see from the log alone why
  a turn's answer went missing or landed under the wrong message.
- Tapping Allow / Deny / Allow-always in Telegram while a permission
  prompt's hook is still parked now answers Claude Code directly with a
  `PermissionRequest` decision instead of injecting `Down`/`Enter`
  keystrokes into the terminal — no more row-order guessing across
  Claude Code releases, and "Allow always" only ever echoes a rule
  Claude itself suggested, never a guessed one. If the daemon is down,
  the hook already gave up, or anything about that path fails, the tap
  falls back to the exact same keystroke sequence as before, with
  identical operator-visible behavior. The audit log now records which
  path actually answered each tap.

### Changed
- A photo or file sent without a caption now reaches claude as just
  `check this: <path>` (`check these: …` for an album) instead of
  "Describe this image" / "Read and analyze this file", which told
  claude what to do with a file you had only meant to hand over.
- The busy card now folds each older run of tool calls into its own
  tappable `▸ N tool calls` block, right where that run happened in the
  timeline, instead of vanishing behind Telegram's own message fold —
  commentary always stays visible, the newest activity is never folded,
  and a still-running (or just-finished) background agent's own tool
  calls get the same fold under its own row once it has three or more.

- Every answer now opens with its session's result line — `💬 name`, or
  `💬 name · Finished (…)` when no finished card is left in the chat to
  show the turn's stats — so a result can be told from a busy card and
  from another session's answer at a glance. The busy card keeps its
  `⏳`/`✅ name · …` status line as its last line, and the merged layout
  carries both lines, one per section, exactly as they appear unmerged.
  Plain-text fallbacks now pack paragraphs into as few messages as fit
  instead of sending one message per paragraph.

### Fixed
- A per-session setting, rename or menu action could silently land on
  a finished twin of the session with the same name (left behind by a
  resume or rename) and never apply to the live one. Looking a session
  up by name now always prefers the live session over a finished one.
- Each sentence on the busy card now sits directly above the tool calls
  its message made, placed from the transcript's own message structure
  rather than a 1.5-second clock. A message that ran several tools one
  after another used to end seconds after its first call, so its
  sentence landed below (or in the middle of) its own rows, a fold could
  mix calls from two stages, and the last sentence before the answer
  could be hidden as if it were the answer and never shown.
- A message sent while a session was busy no longer has its card/answer
  land under whichever message happened to be sent *after* it. The
  reply target now moves only when Claude actually consumes a message
  — absorbed into the turn already running, or picked up as the next
  one — instead of at send time: the busy card, the finished card, and
  the answer all follow whichever message Claude actually consumed for
  that turn. A message Claude picks up only after finishing now gets a
  turn of its own, with its own card and answer under it, instead of
  being lost inside the previous turn's wrap-up.
- A photo, document or album captioned `/<label> …` now goes to that
  session with the prefix stripped, the way a text message does. It
  used to land on whichever session was last active with the caption
  kept verbatim, so Claude Code read `/<label>` as a slash command,
  rejected it in the terminal and never fired a hook — Telegram showed
  a busy card that never finished. A label no session answers to is
  now refused with `⚠️ Unknown session` instead of being sent.
- A message Claude Code rejected outright (an unknown slash command, a
  built-in that only opens a dialog) used to leave the busy card
  spinning for up to ten minutes with nothing in Telegram saying why —
  Claude Code prints the error in the terminal and fires no hook. The
  card now turns into `⚠️ name · Not taken by Claude Code` within
  seconds and the session is idle again; `PROMPT_HOOK_GRACE_SECONDS`
  (default 8) tunes the wait.
- The AUR build file and the Nix flake now list PyYAML and httpx, which
  the daemon imports at startup; an Arch install could previously fail on
  the missing YAML reader.
- A session that was killed but whose socket could not be removed now
  says so in the daemon log instead of silently leaving a socket the next
  scan re-adopts under a derived name.
- `aipager doctor` no longer dies when one check throws; the check shows
  as a warning row naming the error and the rest of the report still
  prints.
- A session launch that dtach refuses now reports a fixed, path-free
  reason in chat (socket already exists, shell not executable, no
  pseudo-terminal, name too long, permission denied, missing directory)
  and keeps dtach's raw message in the daemon log; it used to forward
  that message verbatim, binary and socket paths included.
- A session waiting on a permission prompt or a question could be
  announced as idle when Claude Code sent its "waiting for your input"
  notification; it now stays waiting and the chat gets a one-line
  reminder pointing at the prompt instead, once per wait.

## [0.7.6] - 2026-09-04

### Added
- **Background agents now get their own activity row on the busy card**:
  `🤖 <type> · <activity> · <elapsed>` while running, settling to `✅ 🤖
  <type> · N tool calls · <elapsed>` when the agent stops. An agent's own
  tool calls are folded under its row instead of flooding the parent's
  timeline or its `Bash ×N` tallies, and the full-log `.txt` attachment
  gains an AGENTS section listing every agent that ran the turn.

### Fixed
- The busy card could sit frozen — elapsed counter stopped, tool rows
  still landing — while the session was BUSY. A permission answered in
  the terminal rather than by a Telegram button left the card's animation
  stopped for the rest of the turn (the prompt stops it; only the button
  path restarted it), and a tick that raised ended the animation
  silently. The `tool_use` path now resumes a stopped animation, a
  raising tick is logged and the loop carries on, and the session monitor
  watches every live busy card: no animate task → restart it (WARNING
  `no animate task while BUSY`); alive but no successful edit in 20s →
  one forced refresh through the ordinary edit path (INFO
  `forced stale-card refresh`), at most once per 20s per session. Cards
  showing a permission prompt or a compaction are never touched.
- The idle path could re-deliver a previous turn's answer: a text-less
  turn (ended on tool calls, or a missed-Stop recovery) fell back to the
  session's cached summary, and the recovery path could pick up an
  assistant message written before the current turn even started. Both
  fallbacks are gone; the recovery path now rejects any text older than
  the current turn, and a ring of recently-delivered digests blocks a
  re-send even across a turn reset.
- A finished turn with no body sent a bare "✅ label · Finished" message
  even when the finished card above it already said the same thing; a
  finished turn with no card sent the header and the body as two
  separate messages instead of one. Now nothing extra goes out when a
  card is kept, a truly card-less finish with no body still sends one
  header message with the elapsed time, and a card-less finish with a
  body composes the header and the answer into a single message.
- No busy card went out for the first turns after a daemon restart — a
  self-triggered `<task-notification>` continuation arriving with no job
  left open for it (a restart drops all in-memory job state) silently
  no-opped instead of starting a fresh turn. It now starts a genuine new
  turn with its own card, which also settles any stale card restored
  from disk.
- A photo/document download that hits a transient network error
  (`TimedOut`, a dropped connection) is retried up to three times with a
  short backoff, and the download itself gets a 60s read timeout instead
  of the 20s API default, so a large photo on a slow link no longer fails
  outright on the first hiccup. The failure message now names the file.

- Two uploads landing in the same second no longer overwrite each other:
  the download name is only ever second-resolution (`<ts>_photo.jpg`),
  so every photo of an album used to collapse onto one path.
- A new prompt sent while a previous job's background agent was still
  open left that job's waiting card frozen in the chat for good — "N
  agents still working" under a live Stop button — because the reclaim
  only forgot the card. The superseded card is now settled in place first
  (final ✅ status line, Stop button removed, and the
  `{label}_full_log.txt` play-by-play threaded under it when the finished
  card had to hide anything), then the fresh card goes out as before.
  Nothing else is sent for the superseded job.
- **Allow always could switch a session into auto mode** on Claude Code
  2.1.259+, which added a "Yes, and switch to auto mode" row to Bash
  permission prompts. aipager answers the dialog with keystrokes, and
  Allow-always blindly picked the second row — the "don't ask again" rule
  when claude offers one, but that new row when it does not (most compound
  commands). The hook's `permission_suggestions` now decides: the
  Allow-always button is shown only when a standing rule exists, and a
  stale or unknown tap confirms a single Allow instead of navigating —
  never auto mode. The same guard covers 2.1.259's one-time "block reads
  outside the working directories?" dialog, whose second row is a
  persistent block: a read-only file access (`Read`, `Grep`, `Glob`)
  outside the session's working directory never offers Allow-always. Deny
  is unaffected (it still overshoots onto "No").
  Known limit: for a classifier-blocked, org-capped or remote-sourced ask
  Claude hides the rule row as well, which the hook cannot see; an
  Allow-always there lands on "No" (logged as allowed always, but never
  auto mode). Retiring keystrokes for a hook-returned decision is the
  durable fix.
- **Allow always on a Write/Edit prompt could switch the session into
  `acceptEdits` mode.** A file-write prompt with no derivable per-file
  rule sends `permission_suggestions: [{"type": "setMode", "mode":
  "acceptEdits", ...}]` — the same "auto mode" hazard as above, just for
  edits instead of Bash — and the flag treated any non-empty suggestion
  list as a standing rule. Allow-always is now offered only when the
  list actually contains an `addRules` or `addDirectories` entry.
- **The idle-recovery fallback fired mid-turn during a long-running tool
  call or test suite** (a multi-minute Bash command, or a compaction),
  because it never checked whether a tool/compaction was in flight before
  deciding a quiet, complete-looking transcript tail meant a missed Stop
  hook — the exact false positive the sibling stale-busy check already
  guarded against. It now stands down under the same shared condition
  (`TrackedSession.work_in_flight`), logging one INFO line per stand-down
  episode instead of firing every 2s scan, and a recovery that finds
  nothing new to say (empty, or already delivered) sends no message at
  all instead of a bare "✅ label · Finished (Nm Ns)" for a turn that
  never actually ended.

### Changed
- An album (several photos or documents sent as one Telegram message) is
  now handed to claude as ONE prompt — the caption followed by every file
  path in arrival order — instead of one prompt per item, each of which
  could fail on its own and only one of which carried the caption. If an
  item cannot be downloaded the rest still go out, with a single note
  naming the missing one.
- The permission card shows the real Bash command (or the file path for
  Read/Write/Edit) under claude's description of it, HTML-escaped and
  capped at 300 characters, so you approve what you can read rather than
  the model's own summary.

## [0.7.5] - 2026-08-30

### Changed
- Per-edit diff previews (a separate message for every `Write`/`Edit`)
  are now a `/settings` toggle, **off by default** — settable per scope,
  per session, and from the Mini App. They sat outside the background-job
  model, so an agent's edits posted messages between the busy card and
  the job's single answer; the busy card still lists every edit and the
  Mini App diff viewer is unchanged. The undocumented `AIPAGER_DIFF_VIEW`
  env var is gone — the setting replaces it.
- The card's status line (label · verb · elapsed · cost · tool tallies)
  moved from the TOP to the BOTTOM, and the background-waiting header and
  footer merged into that one line. Telegram parks the viewport at a
  message's end, so a top header scrolled out of sight exactly when a long
  turn needed it; the bottom line is now always on screen, and is never
  shed — the fitter reserves its bytes and the truncation backstop appends
  it after clipping.
- Claude is told, on every Telegram-originated prompt, that a background
  job's interim and final replies reach the user as ONE message, so it
  should not promise to send results separately; if it says so anyway, the
  orphaned "I'll send it when it lands" line is stripped when the interim
  is composed into that single message — narrowly: only a short, ordinary
  prose line that ends its paragraph, carries both a first-person delivery
  phrase and the work it defers to, and is not a list item, table row,
  heading, quote or fenced code; never emptying the text.
- The busy card now sheds in layers instead of a fixed window: everything
  renders until the byte ceiling; over it, tool runs collapse oldest-first
  into in-place "▸ N tool calls" lines between the commentary they sat
  between (the newest run only sheds its own oldest rows, never vanishes);
  only when even that cannot fit do whole oldest sections fold into a
  single "N earlier steps hidden" marker under the header. Commentary —
  the narrative — always outlives tool rows, and the newest commentary
  never disappears. The old fixed 15-tool window, the commentary character
  budget, and the "N earlier tools" top counter are gone.
- Whenever the finished card had to hide anything, or the answer
  overflowed, the close now attaches one {label}_full_log.txt with the
  complete chronological play-by-play (every commentary block and every
  tool row still in memory) plus the full answer — superseding the old
  answer-only response.txt. Clean short turns attach nothing.

- Background jobs now send exactly ONE response — the final result. Interim
  answers no longer go out as standalone messages (a long interim pushed
  the busy card and its waiting status off-screen, making the chat bottom
  read as finished); they stay visible in the card's live timeline and are
  delivered in full inside the single final message, joined ahead of the
  briefing. Every ending path flushes the held content — the
  continuation's Finished, grace expiry, agent-lost, a Stop tapped during
  the wait, /kill, an API-error final, and the session exiting — with one
  deliberate exception: a new prompt superseding the job clears the
  buffer without a flush (the superseded card's last render remains in
  the scrollback).
- The waiting card pins its status to the BOTTOM: the last line always
  reads "⏳ N agent(s) (types) still working · elapsed" and survives every
  render and truncation — Telegram shows the end of the newest message, so
  the bottom is the only always-visible position.

### Fixed
- Background jobs now close honestly: the moment the last background agent
  stopped, a stray idle event could run the full Finished path before the
  continuation turn delivered its result — a premature "Done" card with the
  wrong duration, the interim answer re-posted, and the real briefing
  arriving headerless. The job now stays open across the agent-stop →
  continuation gap (a 60s grace window, armed only after an interim was
  delivered) and through the continuation turn itself; that turn's own Stop
  is the one true Finished.
- The missed-Stop idle-recovery no longer fires while a background job is
  open. Claude Code 2.1.x flushes the transcript lazily (observed lagging
  over an hour), so "transcript finished + quiet" describes the interim
  turn, not the session — the recovery was ping-ponging BUSY→IDLE every few
  seconds through the whole background window.
- Idle-summary dedup now covers the final delivery path too: content
  identical to the last delivered summary is never re-posted, whichever
  stray event re-runs the path. A genuinely repeated answer across two real
  turns still delivers (the hash resets when a new turn starts).
- A job whose continuation never arrives is closed by the monitor once the
  grace window expires — the card resolves to a plain Finished with the
  interim answer standing as the result, instead of ticking forever.

### Added
- A background-job "waiting" card: when a Claude Code turn ends its
  foreground work but launched a subagent that is still running in the
  background, the busy card now stays live, edits in place to
  `🔄 … waiting on background work · N agent(s) (types) · elapsed`
  (Stop still tappable, timer still ticking), and resolves to exactly one
  `✅ Finished` card — anchored at the job's original prompt — once no
  agents remain open. A subagent that dies without a `SubagentStop` no
  longer waits forever: the existing 1h subagent TTL sweep now closes the
  job with an honest `⚠️ Finished (background agent lost after …)` card.

### Fixed
- No more duplicate interim answers: a repeated idle notification with
  byte-identical content while a background job is still open is now
  delivered at most once (content-hash dedup), instead of posting the
  same answer twice on a stray extra `Stop`/`Notification` event.
- The daemon no longer declares "Finished" the moment a turn's foreground
  work ends while a background agent it launched is still running — that
  false-positive card (with a duration anchored at the wrong turn) is
  replaced by the waiting card above; the real `Finished` now fires only
  once no background agents remain open.
- Closed a safety/attribution leak on the self-triggered
  `<task-notification>` continuation turn Claude Code fires when a
  background agent finishes: it no longer resets `last_prompt_origin` to
  "terminal", no longer gets misread as the governing prompt by the
  PreToolUse enforcement scan (which could unrestrict a Telegram-originated
  job's continuation), and no longer triggers the hook's queue-pickup
  matcher — so the job's pinned policy snapshot is never overwritten with
  the unrestricted floor mid-job.

### Added
- `/status` and the session dashboard now show a live `Agents` row while
  subagents are running — the chat half of the subagent visibility the
  busy message already had. The dashboard adds a type breakdown when
  there are few kinds; `/status`, a multi-session overview, keeps a bare
  count.

### Fixed
- Their `Queue` rows now count every message actually waiting — including
  ones already handed to Claude and awaiting pick-up — using the same
  count the Mini App and `/clearqueue` read, instead of showing 0 while
  work was queued.

### Fixed
- A single long turn spawning many subagents can no longer grow the
  per-session agent table without bound: it is now held to the newest 100
  entries (the worst fan-out ever recorded here is 18), with the oldest
  evicted the way the hourly sweep already ages them out. The busy
  message's agent count is unaffected — it never read that table.
- The test suite no longer depends on the invoker's color environment: a
  `FORCE_COLOR`/`CLICOLOR_FORCE` export made two CLI-output tests fail
  locally while CI stayed green. `conftest` now scrubs the color
  variables before anything imports the console module.

### Documentation
- Brought every end-user document back in line with the code: the full
  16-command reference and per-session dynamic commands, the Mini App,
  the immediate message handoff (👀 sent / 👍 picked up), stale-button
  behaviour, the current team setup (`aipager.yaml` + `policy.yaml`,
  owner/admin/user/read_only roles, live reload), the real one-way hook
  channels, and the per-message permission notes in the security model.

## [0.7.4] - 2026-08-23

### Changed
- **Messages sent while a session is busy now reach Claude immediately,
  instead of sitting in aipager's own queue until the current turn
  finishes.** Claude Code already keeps its own not-yet-picked-up queue and
  types straight into a running session's terminal, so aipager now does the
  same — matching "type while it thinks, Claude picks it up at a boundary."
  Three messages sent back to back while busy all reach the terminal right
  away; none of them wait. A message is still held while a permission or
  question prompt is open (unchanged), and new: a message from a different
  Telegram user than whoever is already waiting on an answer is held too,
  rather than silently combining two people's permissions into one turn.
  The interface now shows a 👍 on the specific message Claude has actually
  started working on, distinct from the 👀 every sent message already got.
  Stop's confirmation and `/clearqueue` now report a combined count that
  includes what Claude itself is holding, not only aipager's own queue, and
  both make sure nothing from an interrupted turn is left sitting in the
  input box for the next message to run into.

### Fixed
- **An old Stop button no longer stops whatever you are doing now.** Stop
  buttons normally come off a card when its task ends, but that edit can
  fail — a rate limit, or a message Telegram will no longer edit — leaving
  a live-looking button on an old card. Tapping one interrupted the task
  running at that moment and threw away everything queued behind it,
  mentioning the discard only in a toast that is easy to miss. A tap on a
  card older than the current task now answers "that task already finished"
  and changes nothing. The current card's button, and the Stop on a
  permission or question prompt, work exactly as before. The same applies
  to every other button that can destroy a running session: `/perms`'
  "Stop task & switch", the ⋮ menu's Restart, `/kill`'s confirmation, and
  `/new`'s Replace. Those are worse than Stop — they interrupt *and*
  restart, or kill outright — and none of their cards ever expired, so an
  old one could destroy a task you started hours later. `/new`'s Replace
  was the worst: it relaunches with no way back to the session it killed.
- **A message sent while a permission prompt is open no longer goes into
  that prompt.** When Claude asks to approve a tool — or asks a question —
  the terminal is showing a dialog, and anything typed there is read as an
  answer to it. aipager only held messages back while a session was
  *working*, so a message sent during the prompt itself was typed straight
  into it, Enter included. Every path that carries a prompt now holds it
  instead: normal text, voice transcripts, file captions, templates,
  `/<session> <prompt>`, and slash commands. Held messages are delivered as
  soon as you answer the prompt, and `/clearqueue` still drops them. The
  Retry button is covered too — it outlives the error it was attached to,
  so tapping it later would have replayed your earlier prompt into whatever
  prompt was open by then; it now asks you to answer that one first.

## [0.7.3] - 2026-08-22

### Fixed
- **Opening a session by name now labels it with the name you typed.**
  Typing `/<name>` — or `/<name> <prompt>` — for a session aipager isn't
  tracking yet adopts whatever session is running under that name, but it
  kept the name it worked out for itself rather than the one you had just
  typed. That shows up right after the fix above: rename a session, kill
  it, start one of the original name again within the minute, and typing
  `/<original>` handed back a session still wearing the renamed label. It
  also stuck, because that session then no longer answered to the name you
  typed, sending every later `/<original>` down the same slow rediscovery
  path.
- **Killing a renamed session no longer throws the new name away.** Rename a
  session, kill it, and it came back in the gone list under its ORIGINAL name
  — and resuming it by the name you chose answered "not found" while the old
  name worked. Killing removes the session's record, but its socket outlives
  the kill signal by a moment, so the next scan re-created the record from the
  socket and re-derived a name from it. The name you picked is now kept across
  that hand-off.
- **A descriptively-named session's permission prompt is no longer
  unsendable.** Telegram caps `callback_data` at 64 bytes and drops the
  ENTIRE keyboard — not just the offending button — when any one button
  exceeds it. Every session-scoped button (Allow/Deny/Allow-always/Stop,
  Retry, Compact, Kill, `/new`'s name-conflict prompt, and the
  AskUserQuestion options) used to embed the session's full internal name,
  which silently broke the whole keyboard once a label got long enough —
  33+ characters made the permission prompt itself unsendable, so the
  operator couldn't approve or deny a tool call at all. All of them now use
  the same short per-chat-indexed form the ⋮ menu already proved out, which
  fits regardless of name length. Buttons already sitting in chat history
  keep working exactly as before; a stale or since-deleted session now
  answers "That session is no longer available" instead of failing
  silently. A property-based test walks every `callback_data=` construction
  under `aipager/` and fails if any of them could exceed the limit, so this
  can't quietly regress one call site at a time again.
- **Destructive actions in the Mini App are readable again.** "Delete",
  error messages and the danger buttons were drawn in the theme's raw
  destructive red on a translucent surface, which measured as low as 2.7:1
  against WCAG's 4.5:1 minimum for text that size — worst on clients that
  don't set a destructive colour at all and fell back to a dark red on a dark
  background. The red is now blended toward the theme's own text colour,
  lifting every combination to at least 4.79:1 while staying clearly red.
- **A voice message can now answer the `/new` wizard and a rename prompt.**
  Speaking the session name did not just fail to reach the wizard — the
  transcript was sent to the active session as a prompt, so Claude was asked
  "my project two" as a question while the wizard sat waiting for a name.
  Voice now goes through the same two capture steps typed text does.

## [0.7.2] - 2026-08-21

### Security
- **`aipager config` no longer echoes your bot token.** It was read with a
  plain text prompt, so the token stayed on screen — in scrollback, in screen
  recordings, and in anything that captures a terminal. It is now typed
  blind, like a password. The settings screen also showed the first 10
  characters, which happens to stop exactly at the colon for a 10-digit bot
  id but exposed part of the secret for shorter ids; it now shows the bot id
  and masks the secret entirely, whatever its length. Error messages are
  scrubbed too — every Telegram API URL embeds the token, and the same
  reporting shape appears in three places: the wizard, `aipager doctor`, and
  the preflight `aipager start` runs. All three are covered. Nothing about
  how the token is stored changed.

## [0.7.1] - 2026-08-21

### Fixed
- **A finished session now offers Resume instead of a Restart that could
  never work.** Tapping ⋮ on a session in `/status` always offered Restart,
  but restarting kills and relaunches a RUNNING process — on a session that
  had already ended it could only answer "isn't running", so it took two taps
  to be told nothing happened. A live session is offered Restart; a finished
  one is offered Resume, which picks up its conversation where it left off.
- **`/resume` no longer lists sessions it cannot resume.** A session that
  ended before saving a transcript has nothing to resume from and was refused
  after being offered; those are now left out, with a note saying how many.
  A finished session in that state also says so in its ⋮ menu rather than
  quietly showing fewer buttons.
- **A long session name could break the whole `/resume` list.** Its buttons
  embedded the full internal session name, which reached 71 bytes for a
  long-named session — past Telegram's 64-byte limit, and Telegram rejects the
  entire keyboard rather than the one row, so a single such session made the
  list unusable. The buttons now carry a short reference instead.
- **A session could be named after a command and shadow it.** aipager kept
  two separate lists of names a session may not take — one for Telegram and the
  Mini App, one for `aipager session` — and they had drifted apart in both
  directions. `/app`, `/clearqueue`, `/perms`, `/resume` and `/whoami` shipped
  without ever being reserved, so `/new perms` created a session that shadowed
  `/perms`; meanwhile `aipager session status` was accepted from the terminal
  and shadowed `/status` in chat, and a session named `ls` created from
  Telegram was unreachable via `aipager session ls`. There is now one list,
  shared by both, and a test that fails if a future command is added without
  reserving its name. **You can no longer name a session** `app`,
  `clearqueue`, `perms`, `resume`, `whoami`, `ls` or `list` (in addition to
  the names already refused). Sessions that already carry one of those names
  keep working in full: the reserved check applies when a session is CREATED,
  never when an existing one is relaunched, so `/restart`, `/perms`, `/resume`
  and replace-on-name-conflict still work for them. (The first cut of this
  change got that wrong and would have stranded them.)
- **New sessions are named in lowercase, so they all get a `/shortcut`.**
  `UiOp` becomes `uiop` and `my-session` becomes `my_session`, at every entry
  point: `/new !name`, the interactive `/new` wizard, the Mini App's create and
  rename forms, chat `/rename`, and `aipager session <name>` on the command
  line. A Telegram command may only contain `[a-z0-9_]`, so a name with a
  capital or a hyphen could never have one — this makes the two rules agree
  instead of leaving the mismatch to be worked around. Sessions created before
  this keep their names and still have no shortcut; rename one to give it one.
  `aipager session <name>` still reattaches to an existing session by its exact
  name, so older sessions stay reachable from the CLI.
- **One session named with a capital letter broke the Telegram command
  menu.** Telegram requires a bot command to match `[a-z0-9_]{1,32}` and
  rejects the *entire* `setMyCommands` payload if any single entry breaks
  that rule — it does not skip the bad one. Session names are deliberately
  looser (uppercase, hyphens, up to 64 characters), so a session called
  `Helle` took `/status`, `/new`, `/restart` and every other command down
  with it. The failure was swallowed, so the only symptom was the `/` list
  going wrong with no explanation: **frozen** at its previous contents if the
  chat had a menu already, or **empty** if the chat's first registration was
  the one that included the bad label. Either way it did not recover on its
  own, because the menu is only rebuilt when the set of live session labels
  changes. Labels Telegram cannot accept are now left out of the menu; those
  sessions stay reachable by their keyboard button and by typing `/Name` in
  full.
- **Ten tests only passed on a machine with days of uptime.** They
  fabricated "N seconds ago" as `time.monotonic() - N`, which goes
  negative on a freshly booted host — and a negative stamp loses
  `_quiet_since`'s `max(last_hook_at, busy_started_at)` to whichever
  field still held its `0.0` default, so the stale-BUSY and
  compacting-reclaim branches under test never ran at all. Green here,
  red on every CI runner. They now pin the clock through a `steady_clock`
  fixture. No production change — real `time.monotonic()` is never
  negative.
- **The Python 3.10 CI job could not collect the suite at all.**
  `tests/test_packaging_deps.py` imported `tomllib`, which is stdlib only
  from 3.11, while the project supports 3.10 — so the bare import failed
  the whole job before a single test ran. Skipped there; the assertions
  are properties of `pyproject.toml` and cannot vary by interpreter, so
  the 3.11+ jobs cover them.

## [0.7.0] - 2026-08-20

### Added
- **aipager now owns its runtime environment instead of inheriting an
  accidental one.** Moving the daemon into a `systemctl --user` service
  used to silently break two things at once: PATH and the Claude OAuth
  token, both normally set by shell startup files systemd never sources.
  A session would launch with whatever `claude` happened to be on the
  daemon's bare PATH and no credentials, then sit stuck with no visible
  error. Fixed at the root:
  - **One shared resolver** now picks the `claude` binary everywhere
    (`aipager session`, `aipager resume`, the daemon, doctor, the setup
    wizard) — `claude_path` in `aipager.yaml` → `$AIPAGER_CLAUDE_BIN` →
    `~/.local/bin` → `$PATH` → the usual Homebrew locations, each
    candidate verified with `--version` and de-duplicated by real path.
    Previously six independent lookups could each resolve a different
    binary on the same machine.
  - **Auth is checked twice: cheaply, then for real.** Claude Code's own
    `claude auth status` (JSON, no network call) replaces the
    hand-rolled credentials-file check — the old check was blind to macOS Keychain auth,
    refresh-token-only credentials, and Max-plan logins, all of which
    work fine but look "logged out" to a file check. **A session is
    never refused for looking unauthenticated** — aipager warns and
    launches anyway, letting Claude's own error be the ground truth.
    **`auth status` alone is not enough**: it reports that a credential
    *exists*, not that it *works*. A revoked or expired token still
    answers `{"loggedIn": true}`, so an expired token used to show a
    green `aipager doctor` row while every session silently parked on
    the login screen and hung forever. Once the daemon is up, aipager
    now spends one tiny `claude -p` round-trip (the `haiku` model, a few
    tokens) to confirm the credential really works — **a real network
    call and a real, if negligible, charge on your account, once per
    daemon start — and once more per `aipager doctor` run, which
    performs the same check so its auth row cannot show green for a
    credential that no longer works.** If it comes back rejected, aipager looks for another
    credential that works before saying anything; if the check is
    inconclusive (offline, a timeout, anything unrecognised) it stays
    silent rather than cry wolf.
    The resolved binary, its version and every other install found are
    written to the daemon log and shown by `aipager doctor`, both of
    which stay on your own machine. **Telegram is told nothing on a
    healthy start.** If Claude reports itself logged out, aipager first
    looks for a credential that does work — the service credential,
    `daemon.env`, the environment, a stored login, and your login shell
    — and uses it silently if it finds one. Only when nothing works does
    it send a single message, and that message names just the *kind* of
    credential it found ("a setup token, but Claude rejected it") plus
    how to fix it. It never names a path, a version, or a filename:
    that message reaches every configured scope, so in a team setup an
    absolute path would show every group member the owner's home
    directory and OS username.
  - **The service unit ships with `LoadCredential=`** instead of
    inlining the token into the daemon's own environment — it now stays
    out of `systemctl show`, unit backups, and pasted-in log output. The
    unit is created (or diffed and re-confirmed before overwriting an
    existing one — `--yes` skips the prompt for scripted installs) with
    the installing shell's PATH baked in, `Restart=always`, and no
    longer references a `config.env` the daemon itself renames away on
    first boot. `~/.config/aipager/daemon.env` — a plain `KEY=VALUE`
    file, 0600 — is created automatically the first time you install the
    service (copied from a legacy config, discovered from your login
    shell, or left empty with a warning) so the unit never fails to
    start for want of a credential file.
  - The daemon's control socket moves to `$XDG_RUNTIME_DIR/aipager.sock`
    under systemd (falls back to `/tmp` when unset); `aipager doctor`
    gained a `claude auth` row (never fails the overall check) and a
    `service unit PATH` row that reads the *installed* unit rather than
    just checking it exists; `aipager doctor --fix` is new, and
    interactively offers to discover a credential or pin `claude_path`
    when more than one install is found. See `docs/security.md` for what
    file permissions on the credential do and don't protect against —
    the short version: scope the credential itself, since anything
    aipager can read, the agent it launches can read too.
- **The Mini App now gets a public URL with zero manual setup.** With the
  Mini App enabled and no `MINIAPP_PUBLIC_URL` override configured, aipager
  starts and supervises its own Cloudflare quick tunnel alongside the
  daemon, reads the `https://*.trycloudflare.com` address it's assigned,
  and publishes it to the menu button, the reply keyboard and `/app` —
  the same three surfaces that already agreed on a manually-configured
  URL. If the tunnel dies it's restarted automatically (with backoff, up
  to a bounded number of attempts per run) and the button is republished
  once a new address is found; while there's no working tunnel, there's
  no button rather than a broken one. The `cloudflared` binary is
  downloaded once per version into a local cache and its checksum
  verified before it's ever run — no dependency on a system-installed
  copy. Tailscale auto-detect still works exactly as before, both as a
  manual alternative and as the fallback during the tunnel's brief
  startup window. See `docs/security.md`'s new "Mini App tunnel" section
  for what the published URL does and doesn't protect.
- **Replying to an older message now tells Claude what you're pointing at.**
  Reply to any earlier message in a session — not just the latest one — or
  highlight part of a message before replying, and Claude gets a quiet note
  about what you're referencing: when it was sent, who sent it, and either
  the highlighted fragment itself or an excerpt with the full text saved to
  a file it can read. It's never pasted into the visible prompt and never
  mistaken for a new instruction. Replying to your own earlier message
  (rather than the latest) now also routes correctly to that message's
  session, and a reply's target is scoped to the chat it came from, so the
  same message id in two different chats can never cross-route. This still
  works while a session is busy — the pointer survives the queue and reaches
  Claude once your message is sent, though the full-text file isn't kept for
  a queued reply. A session that's gone now offers a Resume button right on
  its "not found" reply, instead of leaving you to hunt for the right
  command.
- **The session page's ⋮ menu now also switches permission mode, clears the
  queue, compacts now, restarts, and renames.** Switch permission mode toggles
  a session between Ask and Auto — switching to Auto still needs admin, the
  same as everywhere else, and a busy session gets the same "stop the current
  task first?" prompt chat's `/perms` already asks. Clear queue drops whatever
  is waiting behind the current turn without interrupting it. Compact now
  queues a `/compact` behind a busy turn (refusing once the queue is already
  full, rather than dropping it silently) or runs it immediately when idle.
  Restart kills and relaunches a session with its history and permission mode
  intact — useful when a session feels stuck without wanting to lose its
  transcript. Rename changes only the label everywhere it's shown (Mini App,
  chat's dashboard, chat's `/`-command list); the session's actual history and
  working directory never move, and a rename to a name already taken in this
  chat is refused. Every one of these is announced back in the chat the
  session belongs to, same as the four actions already there.
- **The session page can now Stop, Kill, Resume and Delete a session.** A ⋮
  menu in the session's header offers whatever applies to what it is doing
  right now: Stop while it is busy or waiting on you, Kill once it is idle, and
  Resume or Delete once it is gone. Each shares its real implementation with
  chat's own `/stop`, `/kill` and `/resume`, so the two surfaces can never
  drift apart. Stop and Resume act straight away; Kill and Delete open a
  confirmation dialog first, so a mistyped tap can't end a session. Every
  action is announced back in the chat it belongs to, the same way creating a
  session already is. Anyone who can already send a message to a session can
  use these; nothing here needs admin. Delete only forgets a finished session
  from the list — it never touches a transcript on disk, and refuses on
  anything still running.
- **"Reset to defaults" now asks first.** It cleared every one of a session's
  own settings on a single tap, with no undo.
- **The Mini App now has a permanent button in Telegram.** It used to be
  reachable only by remembering to type `/app`. The daemon now puts an *App*
  button next to the message box in every chat it's configured for, and adds one
  to the persistent keyboard beside *Templates* and *Commands* — so the
  dashboard is one tap away, always. The button is published when the daemon
  starts and removed again if the Mini App is switched off, so it never points
  at something that isn't running. Note the trade-off: the button next to the
  message box takes the place of the `/` commands shortcut in that chat —
  commands still work, you just type `/` to see them. Group chats don't get
  either button; Telegram only allows Mini Apps to be opened from private
  chats.
- **Create a working directory from the Mini App.** The New session form's
  working-directory picker has a *New folder* row: pick a directory, type a
  name, and the folder is made and selected before you create the session. A folder
  can only be made inside a directory this chat already works in, the name must
  be a single plain path segment, and a folder that already exists is simply
  selected rather than refused. New folders are announced in chat, and creating
  one needs the same permission as starting a session.
- **The daemon's own directory now appears in the working-directory picker.**
  It is already where a session lands when you don't pick one, so it is not a
  new place to launch — but it does become a place you can create a folder,
  which is deliberate: a fresh install with no sessions yet had an empty picker
  and nothing to create under.
- **Any model name the CLI accepts.** Alongside the quick picks, the Model
  section takes a typed name such as `claude-opus-5` or `claude-fable-5`. What
  you type is shown back in the summary line before you create the session.

### Changed
- **Making a folder and naming a model are now part of the picker they belong
  to.** Both used to be separate panels bolted underneath: the folder control
  sat two collapses deep and needed a directory picked first, six taps before
  you could type anything, and the typed model name appeared in a box outside
  the Model list while the list's own header still read *Type a name…*. Each is
  now the last row of its picker, marked with the same dashed `＋` as the *New
  session* card, and tapping it opens one field right there — the folder field
  carries the parent path inside it and commits on Enter, and the Model header
  shows what you actually typed. Working directory moved out of *Advanced* to
  sit beside Model.
- **The working-directory picker no longer lists the daemon's own directory
  twice.** It appeared as both *Default* and its real path once it became a
  selectable root; there is now one row, marked `default`, and the form starts
  on it.
- **Typing in the new-session form no longer rebuilds it.** Every keystroke used
  to re-render every group on the page, which flickered and threw away which
  sections you had open.
- **A greyed-out Create button now says why.** Choosing to type a model name and
  leaving it empty disabled Create with nothing on screen to explain it.
- **A model the server can't accept is now an error instead of being ignored.**
  It used to be dropped silently, so the session launched on a different model
  than the one picked with nothing on screen to say so.

### Added
- **Everything the Mini App can do is now reachable from chat.** New
  `/restart`, `/rename`, `/delete` and `/diff` commands, plus a "⋮" button
  on every session in `/status` that opens the same actions without having
  to remember command names. `/diff` shows a stat summary inline and
  attaches the full patch as a `.diff` file when it's large.
- **Per-session preferences in chat.** The Mini App could already override
  layout, formatting, answer length and language level *per session*; chat
  could only set them for the whole conversation. Now reachable from
  `/settings → 👤 Per-session preferences` and from any session's ⋮ menu —
  both routes render from one shared function, so they cannot drift apart.
- **`/new` is now interactive.** `/new` with no arguments asks for a name,
  then Auto or Ask mode, then offers Confirm or Optional — where Optional
  exposes model, working directory (including creating a new folder), and
  the four preference fields. `/new !name` is unchanged: same reply, same
  speed, no extra step.
- **A glass design system for the Mini App** — theme-derived translucent
  surfaces with an ambient backdrop, consistent pressed/focus states, and a
  contrast gate in the test suite so it stays legible in both Telegram
  light and dark themes. Falls back to solid surfaces where
  `backdrop-filter` is unsupported, and honours `prefers-reduced-motion`.

### Security
- **The interactive `/new` wizard now checks who is *tapping*, not who
  started it.** Its pending state is per chat, but every step authorized
  against the user who ran `/new` — so in a group, any other member could
  drive someone else's open wizard from the buttons on screen. A member
  with no permission to create sessions at all could tap Confirm and get
  one created, in Auto mode if that is what the original caller had
  chosen; a plain chat message from a bystander could name that session,
  or create a folder on the host through the "new folder" step (and was
  swallowed instead of reaching the session it was meant for). Every step
  now refuses anyone but the caller who opened the wizard, and
  authorizes the acting user at each capability check.

### Changed
- **`/start` lists the commands that actually exist.** Its welcome text
  still advertised only `/status`, `/stop`, `/kill` and `/new`, and
  described `/new` as an alias for `aipager session` — so the commands
  added since were discoverable only from Telegram's `/` menu. It now
  covers the session-management set and says `/new` asks for the details
  itself.
- **The Mini App is now ON by default, which means aipager opens a public
  tunnel unless you tell it not to.** Previously you had to run `aipager
  miniapp enable`; almost nobody did, so the feature effectively did not
  exist. Enabling it starts a Cloudflare quick tunnel that puts a public
  HTTPS address in front of a small server on your machine. Every request
  is verified against Telegram's `initData` signature — the URL is not a
  secret and is not treated as one — but this **is** an internet-facing
  listener that now starts without being asked for. Turn it off with
  `aipager miniapp disable`, and an explicit `enabled: false` in
  `aipager.yaml` is always respected. Note the fallback changed too: a
  missing, empty or corrupt `miniapp:` block now reads as ON rather than
  OFF.
- **The Mini App button is there when you open the chat**, instead of
  appearing only after you send `/app` or trigger some unrelated
  refresh. The first keyboard is held for up to 45s while the tunnel
  comes up so it can carry the button; if the tunnel never arrives the
  keyboard is sent anyway, without it.
- **The Mini App now ships with aipager instead of being an opt-in
  extra.** `aiohttp` moved into the base dependencies, so a plain
  `pip install aipager` / `uv tool install aipager` gets a Mini App that
  works. Previously you had to know to type `aipager[miniapp]`; if you
  didn't, `aipager miniapp enable` appeared to succeed and the server
  silently never started. **This adds about 10 MB** (aiohttp plus
  multidict, frozenlist, yarl, attrs, propcache, aiosignal and
  aiohappyeyeballs) to a roughly 42 MB install. For scale, the setup
  wizard's terminal colouring accounts for about 21 MB of that base.
  `aipager[miniapp]` still installs cleanly — the extra is kept as an
  empty alias so existing install commands and docs keep working. The
  Mini App itself remains **off by default**; this changes only whether
  the dependency is present, not whether the feature is on.

### Fixed
- **Interactive commands now say they need a terminal instead of
  crashing.** `aipager config` in a pipe, a script or CI printed a
  "not a terminal" warning, then raised a bare `EOFError`, then rendered
  that as "aipager hit an unexpected error" with a link inviting you to
  file a bug — against your own shell redirect. It now prints one line
  naming the command and exits 2, with no traceback and no issue link.
  The non-interactive paths are untouched: `uninstall -y`,
  `service install --yes` and `resume <name>` still work headless,
  because the check sits at the prompt rather than at the command.
- **`/app` no longer tells you to install Tailscale.** When the Mini App
  link wasn't ready yet, it printed setup instructions — `curl … | sh`
  and two `sudo tailscale` lines — from a Telegram message. That text
  predated the managed Cloudflare tunnel and was both a violation of the
  "you install aipager and run nothing else" contract and simply wrong:
  the tunnel is automatic, and the only reason there's no link yet on a
  healthy install is that it's still coming up. It now says exactly that,
  and names no command. A separate, honest message covers the case where
  aipager was installed without the Mini App at all.
- **`aipager miniapp enable` no longer claims success it can't deliver.**
  It printed `✓ Mini App enabled` even when the optional `[miniapp]`
  dependency was absent, so the server could never start; the daemon
  logged the real reason where nobody saw it. It now checks first and,
  if the component is missing, says so and gives the one install command
  matched to your installer.
- **`aipager doctor` gained a Mini App row.** An install whose Mini App
  could never start still reported `13 ok · 0 warn · 0 fail`. It now
  warns (never fails — the Mini App is optional) when it's switched on
  in config but not installed.
- **`aipager uninstall` now actually removes the systemd unit.** It tried
  to, via `python -m aipager.cli service uninstall` — but `aipager.cli` is
  a package with no `__main__.py`, so that command failed every time it
  ran, and the failure was swallowed (`capture_output`, `check=False`).
  Every Linux uninstall therefore left an **enabled `Restart=always` unit**
  pointing at the binary it had just deleted, and since the unit sets
  `StartLimitIntervalSec=0` there is no start limiter to give up: systemd
  retried every 5s indefinitely. The unit is now removed in-process. If a
  previous uninstall left one behind, clear it with
  `systemctl --user disable --now aipager.service` and delete
  `~/.config/systemd/user/aipager.service`.
- **`aipager service install` now restarts a daemon that was already
  running.** It used `systemctl enable --now`, which starts a stopped unit
  but leaves a running one untouched — so upgrading left the *previous*
  process serving under the newly written unit. Combined with the control
  socket moving to `$XDG_RUNTIME_DIR`, that stranded daemon kept the old
  `/tmp` socket while the freshly installed hooks addressed the new one:
  hook events went nowhere, and every session sat BUSY with no error in
  any log. macOS was unaffected (its install boots the job out and back
  in). Found by live-testing an upgrade, not by the test suite.
- **The resolved `claude` binary path is now shell-quoted before it reaches
  the session's launch command.** It was the one unquoted value on that
  line — safe only while it could only ever come from a plain PATH lookup.
  Now that it can come from `claude_path` in config or `$AIPAGER_CLAUDE_BIN`,
  an unquoted value would have been a shell-injection sink.
- **Mini App notices are now a floating toast card.** "Session resumed",
  "Folder created" and friends appear as a small card pinned to the top with
  a tick or an exclamation and a colour matching the outcome, instead of a
  banner in the layout — previously each one pushed
  everything below it down for 3.5 seconds and then yanked it back, so the
  list jumped under your finger just as you were reading the result. Fatal
  errors still stay put in the page, where they can't be missed.
- **Telegram flood control no longer mutes the bot for hours.** Outbound
  messages now go through a rate limiter that honours Telegram's own
  "retry after N seconds" instead of hammering the API and failing. Before
  this, one runaway animation earned a 9.6-hour penalty and every later send
  raised an unhandled error — prompts still reached Claude, but no reply
  could be sent back, and the log filled with a traceback per blocked send.
  Transient network errors (Telegram 5xx) are likewise logged as one line
  rather than a stack trace; anything unexpected still gets its full
  traceback.
- **The Mini App no longer offers you a button it hasn't checked.** If the
  public URL doesn't answer — an ephemeral tunnel that died, a stale address in
  config — aipager now publishes no menu button at all instead of one that
  spins forever when you tap it. An absent button is honest; a dead one looks
  identical to a working one.
- **Hardened the Mini App's public surface.** The auth gate now fails closed on
  any unexpected error: a request whose `hash` contained a non-ASCII character
  used to raise out of the signature comparison and return a 500 with a
  traceback, from a caller who had not authenticated at all. Rejection logging
  is now budgeted so a flood of bad requests can't amplify into log writes on
  the event loop that also runs Telegram polling — every request is still
  rejected, only the logging is capped. And the diff route, which can spawn
  over a hundred `git` processes per call, now serialises with a bounded wait:
  two people opening diffs at once still both get results, while a caller
  looping it is refused.
- **A "Compacting…" card can no longer spin forever, or swallow every message
  you send afterwards.** Tapping Compact on a session with nothing to compact
  left the card spinning indefinitely — and because that card held the
  session's only live-message slot, every prompt sent afterwards silently got
  no "Thinking…" card at all. Live cards are now tracked on a per-session
  stack, where a compaction is a layer over the busy card rather than a
  destructive overwrite of it, and each layer carries a deadline. Three
  independent fixes fall out of that: a stuck compacting card no longer blocks
  a new one (it self-heals on your very next message), a confirming hook that
  arrives at 0% context is no longer discarded, and a card whose hook never
  arrives is resolved after three minutes with wording that says the
  compaction was never confirmed rather than claiming it succeeded. The Mini
  App also greys out Compact with a reason when there is no context to
  compact.
- **A session no longer shows its internal name after being killed.** It would
  reappear in the finished list as something like `frontend__d222333444`
  instead of the `frontend` you named it — the trailing part is a private tag
  aipager adds so two chats can each have a session called the same thing.
  The name shown is now always the one you chose. This affected any session
  aipager adopted rather than started itself, not only killed ones.
- **Waking a session you hadn't touched in a while no longer claims it's
  stuck.** Send a message to a session that had been idle for a day or more and
  the daemon would answer, within the same second, with "still working — quiet
  for 20038 min" — a number that was actually the session's whole idle stretch,
  not your turn. The turn then ran perfectly normally. The stall check was
  measuring from the last sign of life of the *previous* turn instead of the
  start of the current one. It now measures from whichever came last, so the
  warning only appears when the turn you are actually waiting on has gone
  quiet, and the minutes it quotes describe that turn. The same fix clears a
  second, much easier way to hit this: leaving a permission prompt unanswered
  for a while and then approving it would also produce the bogus warning
  immediately, because the time you spent deciding was counted as the session
  being silent.
- **Choosing a model no longer causes a duplicate answer.** The model was being
  typed into the session as a `/model` command, which only ran once the session
  first went idle — that is, after your first real message had already been
  answered. The result was a second busy card and a repeat of the previous
  reply, out of nowhere. The model is now set with Claude Code's own `--model`
  flag when the session launches, so there is no extra turn at all.
- **Per-session settings respond to a tap.** A refactor had deleted a variable
  the save handler used on its very first line, so every tap threw before it
  could do anything — no visible change, no request, nothing. The page's
  JavaScript is now executed and driven by the test suite rather than only read,
  which is what finally caught it.
- **Per-session settings can actually be changed.** Every tap on a session's own
  settings was sending the session's name where the setting name belonged, so the
  server rejected it and the option silently snapped back — indistinguishable
  from the feature not existing.
- **Selected options are readable on every theme.** Two earlier attempts still
  painted the theme's accent behind inverted text, which on a light-blue accent
  is unreadable. Selection no longer inverts anything: the text keeps the theme's
  own colour and the accent appears only as a left bar, a faint tint and a check.
- **Opening a session or switching tabs no longer shows a blank panel.** The
  session page paints immediately from what the grid already knows and shows
  shaped placeholders for the parts still loading; revisiting Settings shows the
  values you already had while it refreshes.
- **The Sessions / Settings tabs really do disappear on sub-pages now.** The
  previous attempt set the right flag but a stylesheet rule quietly overrode it,
  so nothing changed on screen. The same override was also stopping the waiting
  count from clearing and the "show N finished" list from collapsing — one cause,
  three symptoms, now fixed for every element at once.
- **Selected options are readable again.** Filled controls painted a theme colour
  behind hardcoded white text, which on lighter Telegram themes made the chosen
  option nearly invisible. They now use the background/foreground pair Telegram
  provides for exactly this, so the selected choice stays legible whatever theme
  you use.
- **The Mini App's New session form no longer bounces back to the grid.** Opening
  it and waiting a couple of seconds threw you back to the session list every
  time — the background refresh treated the form as if it were a session page,
  asked the server for a session that didn't exist, and "recovered" by navigating
  away. Views are now declared in one table that says what each one refreshes, so
  a view can't be half-added like that again.
- **The Sessions / Settings tabs now disappear on sub-pages.** They were still
  showing on the session page and the new-session form, competing with Telegram's
  own back button and making it unclear where you were.

### Changed
- **The Mini App's options are grouped and collapsed instead of a wall of
  buttons.** Each setting is now a labelled row showing the value in force; tap it
  to see the alternatives, each with a line explaining what it does. The selected
  choice is filled and check-marked, and the `default` tag is a proper badge
  rather than text crammed onto the end of a label. Same treatment on the
  Settings tab, the per-session settings, and the new-session form.
- **The model picker explains the choices.** Each alias carries a short line
  (most capable / balanced / fastest) rather than a version number: an alias
  always means "the latest of that family", so a pinned version would be wrong on
  the next release. The actual version a session is running is shown on the
  session itself, sourced from Claude Code's own status line.

### Added
- **Start a session from the Mini App.** The dashed **New session** cell now
  opens a form: a name and a model, with working directory, permission mode and
  the reply-style settings tucked under **Advanced**. Picking a model applies it
  to the new session, and any reply-style choice you make becomes that session's
  own override, leaving the chat-wide defaults alone. It tells you in words what
  is about to happen — which directory, which mode — before you tap Create,
  because launching a process shouldn't be a surprise. A name already in use is
  answered inline so you can rename instead of getting a failed request. The
  directory picker only ever offers directories this chat already works in, and
  the server independently re-checks the choice against that same list, so a
  crafted request cannot start Claude somewhere else — symlinks and `..` are
  resolved before the check, and a directory that merely *starts with* an
  allowed path is refused. Auto mode (`--dangerously-skip-permissions`) needs
  admin here exactly as `/new !name` does in chat, and a read-only member cannot
  create sessions at all. Both surfaces now launch through one shared code path,
  so a session started from the Mini App is registered identically to one
  started with `/new`.
- **Per-session settings overrides.** Any session can now override
  `/settings`'s reply-style options (message layout, simple formatting,
  answer length, language level) for itself, and falls back to the scope's
  own value for anything it hasn't touched. The Mini App session page gains
  a "Per session settings" section: each option shows both what the
  session will actually use and, separately, a small tag on whichever
  option matches the scope's own current default — so overriding never
  hides what you diverged from, and the tag keeps tracking the scope even
  after you override (or the scope default later changes). "Reset to
  defaults" returns a session to inheriting. Chat's `/settings` menu is
  unchanged and stays scope-only, but a session override now names the
  session in its chat mirror line so it is never silently invisible from
  chat. Both the prompt-injection path and the idle-notification layout
  resolve through the same shared function chat and the Mini App both
  call, so the two surfaces cannot disagree about what a session is
  actually using. Writing an override requires only being authorized to
  prompt that session (not full admin) — the same bar an operator already
  clears by typing into it — while a read-only member can see the section
  but not change it.
- **Mini App session page, rebuilt around what Claude last said.** Tapping a
  session now opens a single scrolling page led by the last few lines of
  Claude's reply, with a scannable label/value info line above it and the diff
  collapsed below as "Changed files (N)". A session waiting on you says what it
  is waiting for — the permission prompt or the question — instead of just
  showing the word "waiting". The timeline moved into its own collapsed section
  and, when empty, explains why: it only covers the current daemon run and is
  not saved across restarts, which is why every older session appeared blank.
  Values a finished session never recorded are now omitted rather than rendered
  as "0% ctx · $0.00", and a clean repository says so by name instead of showing
  an empty panel.
- **Mini App Settings tab — every reply-style option on one screen.** Message
  layout, simple formatting, answer length and language level, each with a line
  explaining what it does, all visible at once instead of a tap per value
  through nested menus. Tapping saves immediately; a failed save puts the real
  stored value back rather than leaving a button that lies. The options, their
  order and their wording come from the same source `/settings` renders from, so
  the two surfaces cannot drift apart, and a change made in either shows up in
  the other. This is the Mini App's first write route: it re-verifies your
  Telegram signature on every request, applies the same admin rule chat applies
  to settings changes, validates the value server-side rather than trusting the
  page, posts a one-line note to the chat so the change is on the record, and is
  rate-limited. Non-admins see the settings but cannot change them.
- **Mini App sessions grid, rebuilt as a control panel.** Two columns, with a
  dashed **New session** cell always first and every session ordered by last
  activity. Finished sessions are dimmed and collapsed into a "show N finished"
  group instead of padding the grid — previously a machine with a dozen dead
  sessions opened onto a wall of names with no data behind them. Sessions
  waiting on a permission prompt or a question sort to the very top and put a
  count badge on the Sessions tab, so the one state that costs you time is
  visible without reading the grid. The header shows how many are live and what
  the run has cost in total, relative times tick on their own between refreshes,
  and an empty install now explains itself rather than showing a lone dashed
  box. A second top-level **Settings** tab is present and will hold the defaults
  for new sessions; it currently points at `/settings` in chat.
- **Self-hosted Telegram Mini App server (stage 1 — read-only).** aipager can
  now serve a small dashboard (daemon status + session list) straight from
  the machine it runs on, opened from Telegram via a new `/app` DM command.
  Off by default — no listener, no tunnel, until you run `aipager miniapp
  enable` and restart the daemon. The server binds `127.0.0.1` only,
  hardcoded, never configurable; a user-installed tunnel (Tailscale Funnel
  recommended, Cloudflare or anything else usable via a manual
  `--url` override) is the only intended way in. Every API request is
  authenticated with Telegram's `initData` HMAC signature (freshness-checked
  in both directions, ~5 min window, small clock-skew tolerance) and then
  authorized against the same scope/role rules `/status` already uses — a
  valid signature alone only proves *a* Telegram user, not an authorized
  one. In personal mode (no team/scope config), `/app` and the dashboard it
  links to additionally require the caller to be the operator (the Telegram
  user id behind `CHAT_ID`) — unlike a DM's `/status`, tapping the button
  discloses the tunnel URL itself and produces a credential usable over the
  open internet, so personal mode's usual "anyone who can DM the bot" trust
  model doesn't extend to it. Requires the new `aipager[miniapp]` install
  extra (`pip install 'aipager[miniapp]'`); the base install is unaffected.
  Mini Apps are a private-chat-only Bot API feature, so `/app` in a group
  replies with a plain-text explanation instead of a button. A failure to
  bind the server's port (e.g. already in use) logs a warning and disables
  the feature for that run rather than taking the whole daemon down. This is
  stage 1 of a multi-stage rollout — everything is read-only; settings
  editing, session control, and multi-bot management land in later releases.
- **Mini App sessions grid, drill-down and diff viewer (stage 2 — still
  read-only).** The dashboard from stage 1 grows into a live, auto-refreshing
  grid of every session in your scope (label, status, model, context %,
  cost, last-active), tapping a session opens a drill-down with its complete
  scrollable timeline (no more chat's truncated tool list) and a real diff
  viewer with syntax-colored, foldable hunks. "Waiting on permission" now
  gets one unmistakable status across every session at a glance — derived
  server-side from the same state chat already tracks, never a new status
  value. Diffs come from `git` against the session's own working directory
  (bounded: a hard per-call timeout, capped output size, capped file count —
  never a hang, never a multi-megabyte response, and a non-git/missing/empty
  repo reports cleanly instead of erroring); a file larger than the per-file
  cap still shows its first ~200 KB with a truncation marker rather than no
  content at all, and the timeline is emitted as
  plain structured JSON rather than Telegram markdown. The page adds
  Telegram-native chrome (matches your device's light/dark theme, a back
  button on the drill-down, a haptic pulse on status changes) and is honest
  about staleness — a visible live/reconnecting/offline indicator, polling
  that pauses while the app is backgrounded and refreshes immediately on
  return, and a clear "reopen from Telegram" message instead of retrying
  forever once the page's signed session expires. The API stays strictly
  GET-only — no session control, settings, or other mutating routes exist
  yet. Every request re-verifies `initData` and re-resolves scope membership,
  and a session label is only ever resolved within the caller's own scope —
  a label belonging to another scope 404s identically to one that doesn't
  exist anywhere, so no scope can probe another's session list.

### Changed
- **Mini App settings now live in `aipager.yaml` (config schema v3), not
  `config.env`.** Storing them in `config.env` was a silent-data-loss bug:
  the daemon retires that file on every start once `aipager.yaml` is
  authoritative, so `aipager miniapp enable` survived exactly one restart
  and then turned the Mini App off again with no error and no log line.
  Settings now live in a `miniapp:` block alongside the bot token and
  scopes, which is never retired. The upgrade is automatic and needs no
  action: the daemon carries any existing `MINIAPP_*` values across on its
  next start — including recovering them from an already-retired
  `config.env.retired.*` copy, which on an affected machine is the only
  remaining record of the configured port and public URL. Existing
  `schema_version: 2` files keep loading unchanged and are rewritten to
  v3 the next time the config is saved, so nothing breaks on upgrade.
  `aipager miniapp enable/disable/status` keep exactly the same flags and
  output, and the `MINIAPP_*` environment variables still override the
  file for one-off runs.

## [0.6.1] - 2026-08-15

### Fixed
- **`aipager config` now repoints hooks left behind by an earlier install.**
  An entry counted as "already wired" if its command merely ended in
  `/aipager-hook`, whatever directory it lived in, so once an event was
  written it was never updated. Installing a second way — pipx after pip, a
  venv then a system install, a moved home — left events split across builds:
  seen in the wild with 10 of 15 events on a stale editable venv while the
  rest ran the current one, which silently broke a feature while looking
  correctly configured. Our own hooks (and the `statusLine`) are now moved to
  the running install's path; third-party hooks are never touched, no entry is
  duplicated, and a working absolute path is still never replaced by a bare
  name that Claude Code could not resolve.
- **`aipager status` and `aipager doctor` no longer call a working install
  unconfigured.** Schema v2 made `aipager.yaml` authoritative for the bot
  token, which is what allowed `config.env` to be retired — but nothing
  filled `CHAT_ID`, and both commands gate on it. Every migrated install got
  "aipager isn't configured yet" from precisely the tools you reach for when
  something is wrong. `CHAT_ID` is now derived from the configured scopes
  (a lone scope wins, otherwise the group — the same rule the session
  registry already uses), and an explicitly-set `CLAUDE_TG_CHAT_ID` still
  takes precedence. It stayed hidden because a source checkout has a legacy
  `.env` that fills the gap; only real installs were affected.


## [0.6.0] - 2026-08-15

### Fixed
- **`/perms` no longer destroys the session it is restarting.** Switching
  between Ask and Auto kills the session and relaunches it under the other
  permission flag. `kill_session` sent SIGTERM, unlinked the socket and
  returned immediately, without waiting for the process to actually exit —
  so the relaunch created a new session at the same socket path, and the
  still-dying predecessor removed that socket on its way out. The switch
  reported success and the session vanished two seconds later. The kill now
  waits for the process to exit (escalating to SIGKILL if it outlives a
  short grace, and giving up rather than hanging if it survives even that)
  before unlinking, so no caller that relaunches can be clobbered.
- **A deliberate restart is no longer announced as a crash.** The same
  switch produced three messages: the mode confirmation, then "Session
  exited" from the old session's SessionEnd hook, then "Session crashed or
  killed" from the monitor noticing the socket disappear. Both alarm paths
  now stay quiet for the moment a restart is in flight, so the switch sends
  exactly one message. The quiet window is a deadline that expires on its
  own and is closed early when a relaunch fails, so a genuine crash — before,
  during or after — is still reported.
- **A session is no longer relaunched into a conversation that does not
  exist.** `/perms` relaunches with `--resume <session-id>` to keep the
  transcript, but a session that has not taken a turn yet has no conversation
  on disk, and Claude Code exits 1 with "No conversation found with session
  ID" when asked to resume one. Switching mode on a freshly-created session
  therefore killed it. The resume flag is now dropped when no transcript
  exists for that id — an id with no conversation has no history to preserve.

### Added
- **`/settings` command** — a nested inline-keyboard menu for four
  per-scope preferences: message layout (`card` / `merged` / `replace`),
  simple formatting, answer length (`extra short` / `short` /
  `medium` / `long`), and language level. Layout is pure
  presentation and applies instantly; the other three reach Claude via
  the `UserPromptSubmit` hook on the very next prompt, no session
  restart. Each option's "don't apply any rule" / off state injects
  nothing at all — it's a distinct default choice, not a synonym for
  "normal". Opening the menu is available to any scope member; changing
  a value in a group scope requires admin. Stored in
  `~/.config/aipager/preferences.json`, survives a daemon restart.

### Changed
- **`KEEP_FINISHED_CARD` is now a seed, not the last word.** It still
  supplies a scope's *default* message layout (`card` when true,
  `replace` when false), but a stored `/settings` → Message layout
  preference for that scope now overrides it — including the new
  `merged` mode, a third layout this env var predates. Existing
  `KEEP_FINISHED_CARD=0` installs see no behaviour change on upgrade
  until they tap something in `/settings`.

## [0.5.0] - 2026-08-07

### Added
- **The busy card now stays in the chat after the turn ends.** It used to be
  deleted the moment the answer arrived, throwing away the only record of
  which tools ran, in what order, and what Claude said between them. It is
  now re-rendered once as a finished timeline — settled `✅` footer, Stop
  button removed — and left above the answer. The finished render drops the
  live card's caps: every tool row and every commentary block is shown, and
  tool rows are shed oldest-first (noted as "N earlier tools") only if the
  card would otherwise exceed Telegram's 32 768-byte ceiling. Commentary is
  never shed. Set `KEEP_FINISHED_CARD=0` to restore the old delete
  behaviour. A failed final render is swallowed — the answer still goes out.
  With the card in place the separate `✅ label · Finished (23s)` header is
  redundant, so it is no longer sent: the answer body carries the reply link
  and the tracked message id instead. It still goes out when the card was
  not kept, when the turn produced no answer text, and when the answer
  overflows to a file — that note and the document's reply target live on it.

### Changed
- **Commentary now streams from Claude Code's `MessageDisplay` hook**, not
  from the JSONL transcript. The transcript is written only once a message's
  tool-result round finishes — measured at 2.5 s, 4.5 s and 11.8 s behind
  generation on one real turn — so a sentence introducing a tool could not be
  read until that tool had already completed, and it appeared under a `✅`
  instead of above the `⏳`. The hook fires as the text reaches the screen, in
  paragraph-sized chunks (a 2 768-character message arrived as five), so the
  quote now lands before or alongside the tool row it introduces. Chunks of
  one message grow a single block rather than each becoming a row. The
  transcript path remains as the fallback for a Claude Code that does not send
  the event, and switches off permanently for a session the moment the hook
  proves itself, so the two can never both deliver the same prose. A block is
  shown only once a tool row sits at or after its anchor: the hook streams the
  final answer as well, and that block introduces nothing, so it stays out of
  the card instead of being quoted directly above the message carrying it.
  Prose is anchored where the previous block left off rather than at the tool
  count when it arrives — a short preamble only reaches the hook once its
  message is complete, by which point its own tool rows have already landed.
  For the same reason a batch of tool rows waits up to 1.5 s for the sentence
  that introduced it, so the rows appear together with their quote instead of
  the quote jumping in above them a moment later; measured, that wait is
  20–515 ms. It only runs out when a message called tools without saying
  anything, and those rows then settle so the next sentence lands below them. The hook
  runs inside Claude's own display path, so it skips the statusLine read that
  the other events piggyback. `aipager config` wires the new event; existing
  installs pick it up on the next wizard run.
- **Busy message is now a chronological timeline.** The card interleaves
  Claude's mid-turn prose (`💬`) with the tool rows it already showed
  (`✅` done, `⏳` running, `❌` failed), each block placed where it actually
  arrived — so "let me check X", then the tools, then "layout is clear"
  reads in order. Placement is derived from the transcript's own byte order,
  not from when the hooks fired: Claude Code runs its PreToolUse hook before
  it flushes the assistant entry, so the tool row exists by the time its
  introducing prose is readable. A block appears whole as soon as it is read
  from the transcript; there is no character-by-character reveal. Older tool rows
  collapse into an "N earlier tools" line past 15, and commentary anchored
  to a collapsed row moves to the top of the visible window rather than
  disappearing. Only the most recent 600 characters of prose stay visible,
  dropped a whole block at a time, so the card stays glanceable on a long
  turn. Below a divider, a footer shows elapsed time, turn cost and the
  tool tally. Hook events (`tool_use`, `tool_done`, `subagent_start`, etc.)
  trigger immediate card updates (debounced at 0.9 s); the clock-only
  refresh falls back to 3 s when nothing has changed. Edits are serialised
  per session, so a hook-driven update cannot race the animation loop into
  Telegram's `400 canceled by new edit message request`. Every edit carries
  the Stop button. Groups and DMs use the same path.
- **Card layout: status back on the top line.** Elapsed time, turn cost and
  the tool tally ride on the header (`⏳ **label** · Working · 20s · $0.12 ·
  Bash ×2`) as they did before the streaming rework, so the divider and the
  separate footer are gone. Elapsed counts from `0s` instead of staying blank
  until 2 s and then jumping straight to `5s`. Claude's prose renders as a
  blockquote and tool rows as monospace code spans — a summary full of globs
  and paths is now literal, so it needs no backslash escaping, and a summary
  containing backticks gets a longer fence rather than breaking out of it.
  A tool row is still drawn the moment its hook fires, so it shows as `⏳`
  and flips to `✅` when it completes; the prose introducing it therefore
  arrives a second or two later and inserts itself above the row. Holding
  the row back until the transcript placed it would remove that shuffle, but
  it would also mean a tool finishing in under ~2 s never appeared as
  running at all — the live `⏳` was judged worth the shuffle.

### Removed
- **Removed the `sendRichMessageDraft` busy-message path.** The API itself
  works — a live probe pushed 24 updates with zero failures, rendering on
  both Desktop and Android — and it is the only way to get Telegram's native
  word-by-word typing animation, which `editMessageText` cannot reproduce.
  It was still rejected, on three grounds:

  1. **A draft is a 30-second ephemeral preview.** Per the Bot API docs, it
     "acts as a temporary 30-second preview — once the output is finalized,
     you must call `sendMessage` with the complete message to persist it",
     and clients drop it after `message_typing_draft_ttl` (30 s) or as soon
     as a real message arrives in the chat. aipager turns run for minutes,
     so keeping a draft alive means pushing updates continuously for the
     whole turn. There is no quiet keep-alive.
  2. **Streaming a draft locks the composer on Telegram Android** — the send
     button becomes a loading indicator and the user cannot reply
     (bugs.telegram.org/c/62189, closed by Telegram as intended behaviour).
     Reproduced on real hardware on 2026-08-04; Desktop is unaffected, which
     is why an earlier Desktop-only test looked clean. Combined with (1),
     the composer would stay locked for the entire turn. Queuing a follow-up
     prompt mid-turn is a core aipager feature, so this is disqualifying.
  3. **Drafts cannot carry a `reply_markup`**, so the Stop button — the one
     control the user needs mid-turn — could not be attached.

  There is no third mechanism: the native animation and mid-turn replies are
  mutually exclusive on Android. Do not reinstate drafts without new evidence
  that Telegram has changed (1) or (2).

### Fixed
- **"Deny" on a permission prompt no longer runs the tool.** The buttons
  drive Claude Code's cursor menu, and the assumed order was wrong: Deny
  stepped down one item onto "Yes, and always allow …", so refusing a
  tool executed it *and* took a session-wide grant — while the toast, the
  tool history and the audit log all said "Denied". Deny now overshoots
  past the end of the menu, which clamps on its last item, so it lands on
  the refusal whatever the prompt's shape. **Allow always** correspondingly
  drops from two Downs to one; on a prompt with no scope to widen it
  refuses rather than guessing, since a mistap must never broaden
  permissions. Present since 0.4.21.
- **"No response requested." is no longer published as the session's
  answer.** That line is not aipager's — Claude Code writes it into the
  transcript when a turn ends without producing any text, typically after
  an auto-compact. aipager read it back as the reply and streamed it into
  the live draft. A turn that produced nothing now sends the header alone
  rather than a placeholder, and deliberately does not fall back to the
  previous turn's cached answer, which would read as a plausible reply to
  the wrong prompt. Genuine API errors (rate limits, expired auth, 5xx)
  are recorded the same way but are still surfaced with their error card
  and retry button.
- **Streaming no longer stops after the first chunk.** The transcript
  reader advanced its byte offset one past the end of each line, so every
  line appended after it lost its first character, failed to parse, and
  was silently dropped.

## [0.4.28] - 2026-08-03

### Changed
- **The "still working" note no longer reads as an error.** A quiet
  session is almost always healthy — a long tool call, a heavy
  generation, a compaction — but the note announced itself with a
  warning triangle above a wall of failure causes, so people read it as
  a crash report and interrupted sessions that were fine. It now leads
  with an hourglass and a single line ("still working — quiet for N
  min"), one reassuring sentence, and the diagnostic causes collapsed
  behind an expandable quote that only opens if tapped. The **Stop**
  button is unchanged.
- **The note waits 10 minutes instead of 2.** `STALE_BUSY_TIMEOUT` rises
  from 120s to 600s, above the duration of nearly every legitimate quiet
  stretch, so the note becomes rare enough to be worth reading. Still
  overridable via the environment variable. A hung permission prompt now
  surfaces at 15 minutes rather than 7.

### Fixed
- **Transcript reads no longer guess which file belongs to a session.**
  When a session had no hook-stamped transcript path, four call sites
  fell back to scanning `~/.claude/projects` for the most recently
  modified JSONL on the machine and caching it under the session name
  for five minutes — with no check that the file had anything to do with
  that session. On a busy host the winner was routinely somebody else's
  conversation, which was then published into this session's chat. The
  fallback is gone; every path now uses only the transcript the hooks
  stamped, and reads nothing when there is none. The trade-off is
  deliberate: a session whose `Stop` hook is missed no longer
  auto-recovers from a guessed transcript and instead falls through to
  the "still working" note above.

## [0.4.27] - 2026-08-03

### Added
- **Replies now render as real Telegram rich messages.** Claude's raw
  markdown is sent through Bot API 10.1 `sendRichMessage` instead of
  being converted to a narrow HTML subset. GFM tables keep their column
  alignment, fenced code is syntax-highlighted and stays in one block,
  nested bullets keep their markers, task lists become real checkboxes,
  and `---` renders as a rule. `~~strike~~` and `***bold italic***` now
  work — the latter previously produced improperly nested HTML that
  Telegram rejected outright, silently losing the entire reply.
- **Right-to-left replies are detected and marked.** Persian and Arabic
  answers are sent with `is_rtl`, so they align and bullet correctly.
- **Live streaming in direct messages.** While a turn runs, new assistant
  text is streamed into an ephemeral draft via `sendRichMessageDraft`,
  then persisted as a normal message when the turn ends. Drafts are a
  Telegram private-chat feature, so group scopes are unaffected. The busy
  message, its **Stop** button and the token/cost stats are unchanged —
  drafts carry no keyboard, so streaming runs alongside them rather than
  replacing them.
- Any rich-message failure falls back to sending the raw markdown as
  plain text with no parse mode, which cannot fail to parse. A reply can
  no longer be lost to a formatting error.

### Changed
- The expandable-blockquote wrapper is gone. Answers render expanded
  instead of collapsing to two lines behind a chevron, and a blockquote
  now appears only where the markdown actually asked for one.
- The reply ceiling rises from 4096 to 32768 bytes, retiring most
  truncation: the head/tail split, the `TRUNCATED` banner and most
  `.txt` attachment fallbacks no longer trigger.

### Fixed
- **The bot token no longer appears in the logs.** `httpx` logs every
  request at INFO, and the Bot API embeds the token in the URL, so each
  `getUpdates` poll printed it in plaintext. Now suppressed to WARNING.
- **A session's draft can no longer stream another session's transcript.**
  Transcript discovery picks the most recently modified file across all
  projects and caches it for five minutes without checking ownership, so
  any concurrently-running session could win the race — and a byte offset
  measured against one file could be applied to another, emitting an
  arbitrary slice of it. The transcript is now resolved once per turn
  from the hook-stamped path and pinned for that turn's duration.

## [0.4.26] - 2026-08-02

### Fixed
- **A session no longer answers a new prompt with the previous turn's
  reply.** The idle-recovery fallback — which rescues a session whose
  `Stop` hook was missed — measured transcript quiet time in absolute
  terms, never against when the current turn began. A turn whose prompt
  never reached `claude` therefore looked identical to one that had
  finished and gone quiet: eight seconds in, the monitor read the
  *previous* turn's transcript tail, declared the turn complete, and
  published that turn's last message as the answer. It arrived as a
  confident "Finished", so the only symptom was a reply that did not
  match the question. Recovery now requires the transcript to have been
  written since the turn started, and a turn that never really started
  falls through to the honest "silent for 2+ min" warning instead.

## [0.4.25] - 2026-07-27

### Fixed
- **`/kill` no longer reports success while leaving a live `claude`
  process behind.** `kill_session` shelled out to `fuser` to find the
  dtach process, swallowed every failure, deleted the socket anyway,
  and returned success regardless. On images without `fuser` — which
  included the published Docker image — `/kill` was a silent no-op:
  the session kept running and burning tokens, and relaunching it
  produced two `claude` processes writing the same transcript. PID
  discovery now falls back to scanning `/proc` when `fuser` is
  unavailable, and a failed kill returns failure and keeps the socket,
  which is aipager's only handle on the process. `psmisc` was added to
  the Docker image.
- **Far fewer false "Silent for 2+ min" warnings.** The busy/idle
  state machine now subscribes to four more Claude Code lifecycle
  hooks — `StopFailure`, `PostCompact`, `SubagentStart` and
  `PostToolUseFailure` — so it observes turn, tool and compaction
  completion directly instead of inferring them. A turn that ended in
  failure, or a tool call that errored, previously left the session
  stranded in "working" until the warning fired. The new subscriptions
  are patched into `~/.claude/settings.json` automatically on the next
  `aipager start` — no config re-run needed, and hand-authored hooks
  are left untouched.

## [0.4.24] - 2026-07-26

### Fixed
- **`aipager doctor` and `aipager status` no longer crash on a
  malformed config.** A hand-edited `~/.config/aipager/aipager.yaml`
  that failed to parse took down every command, including `doctor` —
  the exact command the generic error handler tells you to run. The
  parse failure is now recorded instead of raised: `doctor` reports it
  as a failed check (`✗ Config file parses`) and completes its full
  run, and `status` prints the parse error above its normal output
  (`status --json` gains a `config_error` field). The daemon still
  refuses to start, but now names the file and the specific error
  instead of claiming aipager "isn't configured yet".
- **Running the test suite from a source checkout no longer overwrites
  your real config.** Tests derived their paths from `$HOME`, so a
  local `pytest` run could rewrite `~/.config/aipager/aipager.yaml`,
  `~/.claude/settings.json`, and the pending-users queue. Every
  home-derived path is now redirected to a temp directory, with a
  session-level guard that fails the run if anything under `$HOME` is
  touched. Only affects people running the suite from a checkout —
  installed users were never at risk.

## [0.4.23] - 2026-07-21

### Added
- **Ask / Auto permission mode UX for sessions.** Each session now has
  a persisted mode: **Ask** (💬 — Claude prompts before each tool
  call, the current default) or **Auto** (🤖 — Claude runs tools
  without prompting, corresponds to
  `--dangerously-skip-permissions`). Persisted per session in
  `~/.claude/aipager-sessions.json`, restored on daemon restart, and
  respected on `/resume` by default.
- **`/perms` Telegram command for mid-session mode switching.** Toggles
  the active session's mode via kill + resume (transcript and cwd
  preserved). Ask → Auto shows a confirmation keyboard; Auto → Ask
  fires immediately. If the session is BUSY, offers a
  `[🛑 Stop task & switch]` / `[⏳ Not now]` choice instead of
  silent-refusing. Implementation note: Claude Code's
  `bypassPermissions` mode is launch-time only, so aipager kills and
  relaunches with `--resume <id>` — you keep your full transcript.
- **Inline `/resume` picker with per-session mode choice.** Telegram
  `/resume` now shows a paginated glass-button list of previous
  sessions (each row: 💬/🤖 icon + label + relative time). Tap a
  session → a follow-up mode picker asks whether to resume as Ask or
  Auto, with `(default)` labelling the session's persisted mode. CLI
  `/resume` keeps its text picker but respects the persisted mode.
- **`!` prefix override on `/resume`.** Symmetric with `/new !name`:
  `/resume !ben` forces Auto, `/resume ben` forces Ask, `/resume`
  (picker) uses the persisted mode as the picker default.
- **Enriched `/new` reply.** After `/new ben`, aipager replies with
  mode icon + name, model, launch cwd, and a `/perms` nudge — so you
  see at a glance which mode a session is in, where it's rooted, and
  how to change modes.
- **Default mode wizard step.** `aipager config` now asks whether new
  sessions should default to Ask or Auto. Stored in
  `~/.config/aipager/aipager.yaml` as `default_mode`. `/new <name>`
  respects the default; `/new !<name>` still forces Auto explicitly.
- **"Allow always" button on the permission-prompt keyboard.** The
  keyboard for tool-call prompts is now a 2×2 grid:
  `[✅ Allow] [❌ Deny]` / `[🟢 Allow always] [⏹ Stop]`. Tapping
  "Allow always" maps to Claude Code's own "Yes, and don't ask again
  this session" option.
- **Team-mode admin gating.** In group mode, switching a session to
  Auto (via `/perms` or `/new !`) requires the caller's role to be
  `admin`. Non-admins get a polite denial.

### Changed
- **User-facing terminology scrub.** Replaced "dangerous" and "unsafe"
  wording in Telegram messages, wizard prompts, `/new` help text, and
  README with mode-neutral language (Ask / Auto / restricted). The
  underlying `--dangerously-skip-permissions` CLI flag reference is
  kept intact (it's Anthropic's flag name).

## [0.4.22] - 2026-07-21

### Fixed
- **`aipager-hook` no longer balloons to multi-GB RSS on large
  transcripts.** `_origin_from_transcript` and
  `_turn_already_blocked` in `aipager/dtach/enforce.py` used to do
  `Path(path).read_text().splitlines()` on the ENTIRE transcript on
  every PreToolUse — allocating 1–2 GB per hook subprocess for a
  500 MB transcript. dmesg had shown hook OOMs at 767 MB, 1.3 GB,
  and 5.2 GB anon-rss inside container cgroups. Both functions now
  stream the transcript from EOF backwards via a new
  `_iter_lines_reversed` helper and short-circuit at the last real
  user prompt — typical work is a few KB instead of hundreds of MB.
  Multi-byte UTF-8 characters at chunk boundaries are buffered
  correctly (Persian/Arabic content preserved).

### Added
- **Hook subprocesses now cap their own address space at 1 GB
  (`RLIMIT_AS`).** Baseline is ~34 MB VmSize, so 1 GB gives ~30×
  headroom over realistic legitimate use while still catching true
  runaways (dies with MemoryError instead of eating host RAM). Users
  who previously deployed manual `ulimit` wrappers
  (`aipager-hook-capped.sh`) no longer need them. Applies to both
  `aipager-hook` and `aipager-statusline`.
- **Telegram notification when a hook subprocess trips the RAM cap.**
  Users see "⚠️ session · memory cap hit during `<tool>`" in the
  session's chat, so a silent dropped event no longer goes unnoticed.
  Uses a zero-allocation pre-opened socket + pre-serialized payload
  so the notification path survives even when no new memory can be
  allocated. Includes the in-flight tool name when stdin was parsed
  before the balloon (typical case); falls back to a bare "cap hit"
  message otherwise.

## [0.4.21] - 2026-07-21

### Fixed
- **Duplicate Telegram replies on upgrade when settings.json points at
  a wrapper script around `aipager-hook`.** `_has_hook_cmd` now
  recognizes any command whose basename starts with `aipager-hook`
  (catches user-deployed wrappers like `aipager-hook-capped.sh` used
  for ulimit / rate-limit / logging), so bootstrap doesn't
  re-inject a duplicate hook entry alongside them. Belt-and-braces:
  the hook receiver also drops identical `(session, event, payload)`
  events within `HOOK_DEDUP_WINDOW_SECONDS` (3 s default,
  env-overridable), so any future wiring variant that slips past
  detection still cannot produce user-visible duplicates.
- **Two `aipager start` invocations can no longer both start.** The
  existing socket-probe check has a millisecond-scale race window
  where two daemons can both pass the probe and the second's
  HookReceiver silently steals the socket via unlink+rebind. Added a
  fcntl advisory lockfile at `~/.local/share/aipager/daemon.lock`
  held for the daemon's lifetime — atomic, process-associated
  (auto-released on any exit including SIGKILL), no polling. Second
  daemon exits with a clear "aipager already running (pid=X)"
  message.

## [0.4.20] - 2026-07-21

### Fixed
- **"Dead placeholder" credentials files now get stashed so
  `CLAUDE_CODE_OAUTH_TOKEN` can take over auth.** 0.4.19 protected all
  empty-token files from being renamed, but that left genuinely dead
  placeholders — files where BOTH `accessToken` and `refreshToken` are
  empty strings — sitting in place and shadowing the env token, with
  Claude Code trying to refresh via the empty refresh token and
  failing 401. Observed in production on a Max-plan container where
  the credentials file had been cleared. The stash logic now also
  fires when both tokens are empty (no material to authenticate with,
  no refresh path). Refresh-token-only files (empty `accessToken` but
  non-empty `refreshToken`) are still left alone — Claude Code may
  still refresh successfully through them.

## [0.4.19] - 2026-07-21

### Fixed
- **The 0.4.18 credentials-file stash no longer touches placeholder
  files with empty tokens.** Observed on Max-plan containers:
  `~/.claude/.credentials.json` can hold only account-level metadata
  (`accessToken=""`, `refreshToken=""`, `expiresAt=0`,
  `subscriptionType="max"`) while Claude Code manages auth through a
  non-file path (device auth / account UUID / server-side session).
  Those files LOOK expired to the stash logic but are load-bearing for
  their auth setup. The stash now additionally requires a non-empty
  `accessToken` string before renaming — placeholder / cleared files
  are treated as opaque state and left alone.

## [0.4.18] - 2026-07-21

### Fixed
- **Interactive sessions no longer 401 when a stale
  `~/.claude/.credentials.json` shadows a valid
  `CLAUDE_CODE_OAUTH_TOKEN`.** 0.4.13 taught the launcher to keep the
  env token when the credentials file is expired, but Claude Code's
  interactive mode still prefers the on-disk file over the env token
  even when the file's `expiresAt` is in the past — resulting in
  "Please run /login" for the user despite a perfectly valid env token
  in the process environ. The launcher now atomically renames the
  expired file to `.credentials.json.stale` at session launch (only
  when the env token is present as a safe fallback), letting claude
  fall back to the env token. Idempotent, reversible (`mv` the
  `.stale` back after a successful `claude auth login`), and no-op on
  every other auth configuration (env-only, creds-fresh, creds-only).

## [0.4.17] - 2026-07-17

### Fixed
- **Telegram flood-control no longer wedges the daemon for hours.**
  A single `sendMessage` 429 with a pessimistic `retry_after` (Telegram
  can return values in the multi-hour range) used to trigger a bare
  `asyncio.sleep(retry_after)`, blocking every subsequent send behind
  it. `retry_after` is now capped at `TELEGRAM_MAX_RETRY_AFTER`
  (default 90 s, env-overridable) — over the cap, the send fails
  fast so the caller sees the failure.
- **Users now get a visible signal when their reply is dropped due
  to flood-control.** On give-up, aipager sets a 🚨 reaction on the
  Telegram message that couldn't be answered. The reactions endpoint
  is in a different flood-control bucket from `sendMessage`
  (empirically verified: while `sendMessage` was returning 429,
  `setMessageReaction` continued to return 200 OK on the same bot
  token), so this signal reliably reaches the user even during a
  full send-block.

## [0.4.16] - 2026-07-17

### Fixed
- **No more false "Stuck on Working for 2+ min" warnings during
  auto-compaction, extended thinking, or heavy first-response on huge
  contexts.** 0.4.12 covered long tool calls; this release covers the
  remaining gaps. The stale-busy detector now also stands down while
  `PreCompact` has fired without a matching post-compact `SessionStart`
  (capped at 30 min via `COMPACT_INFLIGHT_MAX_SECONDS`), and when the
  session's statusLine file was updated within `STATUSLINE_ALIVE_SECONDS`
  (60 s default) — a universal heartbeat signal for "session is doing
  something" that catches extended-thinking / rate-limit-backoff cases.
  Both env-overridable.
- **The warning text itself is now neutral.** Previous copy led with
  "Anthropic subscription / credit balance ran out — check your
  dashboard" which needlessly alarmed users when the session was just
  processing. New copy leads with benign causes (long tool call, heavy
  generation, compaction) and only mentions subscription/network at the
  end. Title changed from "Stuck on Working" → "Silent for X+ min".

## [0.4.15] - 2026-07-14

### Fixed
- **The tool-XML sanitizer added in 0.4.14 no longer eats legitimate
  code examples in markdown fences.** If the assistant explained
  Claude's tool-use format with a fenced block containing
  `<invoke>` / `<parameter>` / `<function_calls>` tags, 0.4.14 stripped
  the whole block and the user saw only the surrounding prose. The
  sanitizer now walks the text in triple-backtick-aware chunks — tags
  inside fences survive verbatim, tags in prose still get stripped.
  Empirical basis: 0/116 real leaks in production had XML inside
  fences, so fence-awareness loses nothing on the strip side.

## [0.4.14] - 2026-07-14

### Fixed
- **Leaked tool-invocation XML no longer bleeds into Telegram replies.**
  Long-context degradation on newer Claude models can cause the
  assistant to type its tool-use markup (`<invoke name="Bash">`,
  `<parameter>`, `<function_calls>`) as plain-text content instead of
  using structured tool_use blocks. When that happened, aipager's
  summary forwarded the raw XML verbatim — huge blocks of unreadable
  garbage in the chat. The assistant-summary path now scrubs those
  patterns at both source points (the transcript-fallback path and
  the hook-JSON primary path), so the user-visible reply stays clean
  even if the underlying model is misbehaving.

## [0.4.13] - 2026-07-11

### Fixed
- **Headless / setup-token installs no longer break with "Not logged
  in · Please run /login".** Every spawned session used to strip
  `CLAUDE_CODE_OAUTH_TOKEN` from its environment on the assumption
  that a fresh `~/.claude/.credentials.json` was authoritative. On
  headless hosts that use `claude setup-token` — where the env var
  IS the primary credential and the credentials file is missing or
  stale — this killed auth on every new session. The strip is now
  conditional on the credentials file being present and unexpired;
  otherwise the env token is kept intact. Reminder for headless
  operators: export `CLAUDE_CODE_OAUTH_TOKEN` in whichever process
  starts the daemon (systemd unit, docker run `-e`, or the shell
  running `aipager start`) so spawned sessions inherit it.

## [0.4.12] - 2026-07-11

### Fixed
- **No more false "Stuck on Working for 2+ min" alert during long tool
  calls.** The stale-busy detector fired whenever no hook event
  arrived for 2 minutes, but no hooks fire between a `PreToolUse` and
  its matching `PostToolUse` — so any single Bash / WebSearch / large
  fetch that ran longer than the threshold triggered the alarm with
  misleading advice about credit balances. The monitor now tracks
  tool-in-flight state and stands down for up to 15 minutes; genuinely
  wedged tools still surface at the cap. Env-overridable via
  `TOOL_INFLIGHT_MAX_SECONDS`.
- **`aipager config` wizard now lets you pick `owner` when adding a
  DM scope.** For single-tenant friend deployments (one friend per
  container, they own the whole thing), the correct role is `owner`,
  but the wizard was actively hiding that option — so every friend
  was silently created as `user` and had legitimate operations blocked
  by the safety floor. Default is still `user` so multi-user daemons
  don't accidentally grant bypass.

## [0.4.11] - 2026-07-10

### Fixed
- **Sessions no longer strand in BUSY when the Stop hook is missed.**
  Newer claude-code appends bookkeeping records (`last-prompt`,
  `ai-title`, `mode`, `permission-mode`) after the final assistant
  message. The idle-recovery detector treated them as unknown tail
  entries and refused to declare the turn finished, so the Telegram
  busy bubble animated forever. The tail-walk now skips any record
  without a `message` field — real turn entries always carry one —
  while unknown message-bearing types still conservatively count as
  turn-in-progress.

## [0.4.10] - 2026-07-10

### Fixed
- **/resume picker buttons now work for scoped session names.** The
  picker's callback derived the session label by stripping the
  `claude-` prefix from the internal name, which left the scope suffix
  (`name__d<chat_id>`) attached — so the resume lookup, which matches
  on the user-facing label, always failed with "No session named X in
  history". The callback now resolves the label from the registry
  entry, the same way the /new conflict handler already did. Typing
  `/resume <name>` by hand was unaffected.

## [0.4.9] - 2026-06-25

### Fixed
- **Don't show "Rate limit hit" when Claude is just talking about rate
  limits in its reply.** The error-detection regex matched any
  occurrence of "rate limit" / "rate-limit" / "ratelimit" anywhere in
  Claude's final-turn text, so casual prose like "Waiting on the
  NearBlocks rate-limit" triggered a false-positive warning bubble on
  Telegram even though the API call had succeeded. The matcher is now
  anchored on tokens that only appear in real Anthropic errors
  (`API Error: 429`, `HTTP 429`, the structured `rate_limit_error`
  token, and the canonical body "This request would exceed your
  account's rate limit"). Reported via Telegram on 2026-06-25.

## [0.4.8] - 2026-06-21

### Fixed
- **Auto-wire `aipager-hook` + `statusLine` into `~/.claude/settings.json`
  at daemon start.** Containerized / scripted installs that skip
  `aipager config` had no hooks configured in Claude Code, which meant
  the daemon never learned each session's transcript path or session id
  — so `/resume` always returned an empty picker, the Stop-hook BUSY→IDLE
  fast path couldn't fire, and PreToolUse safety enforcement didn't run.
  The boot-time bootstrap (introduced in 0.4.7) now also writes the same
  hook entries the wizard would write, idempotently. Skips silently when
  `aipager-hook` isn't on PATH (broken install — don't poison settings
  with a command Claude can't execute).

## [0.4.7] - 2026-06-21

### Fixed
- **Bootstrap Claude Code's first-run acceptance flags on `aipager start`.**
  Sessions launched with `--dangerously-skip-permissions` (from `/new !name`)
  used to die instantly on the first prompt: Claude shows a "WARNING: Bypass
  Permissions mode" confirmation picker that the user can't see or dismiss
  over Telegram, so their first message arrives as Enter on the default
  "No, exit" option. Likewise a fresh working directory triggers the
  "Do you trust this folder?" picker the same way. The daemon now idempotently
  writes `skipDangerousModePermissionPrompt: true` to `~/.claude/settings.json`
  and trusts the daemon's working directory in `~/.claude.json` at startup,
  so both pickers are pre-accepted by the time the first session launches.
  Affects users who deploy the container image or skip the wizard.

## [0.4.6] - 2026-06-20

### Fixed
- **Stop pinning spawned sessions to an inherited setup-token.** If the
  daemon was started with `CLAUDE_CODE_OAUTH_TOKEN` in its environment
  (the long-lived setup-token used to bootstrap containers), every
  dtach-spawned claude inherited that token and used it for the whole
  session, overriding any fresh credentials written by
  `claude auth login`. When the setup-token expired or its scope was
  too narrow, sessions died on the first API call. The launch wrapper
  now unsets `CLAUDE_CODE_OAUTH_TOKEN` (alongside the existing
  `unset CLAUDECODE`) so each session reads from `~/.claude/.credentials.json`.

## [0.4.5] - 2026-05-30

### Fixed
- **Recover stranded BUSY sessions when the Stop hook is missed.** If
  Claude's Stop hook never reached the daemon (e.g. you interrupted a
  pending permission and then immediately sent a new prompt), the
  affected session used to sit in BUSY forever — the "Thinking…"
  message animated indefinitely and new prompts queued behind it,
  making the bot appear unresponsive. The session monitor now reads the
  transcript every 2s and recovers a BUSY session to IDLE once the turn
  has clearly ended (assistant entry with a non-`tool_use` stop_reason,
  or a user interrupt marker) AND the transcript has been quiet for
  ≥`AIPAGER_IDLE_RECOVERY_GRACE` seconds (default 8), firing the same
  `idle_prompt` finalisation the hook would have done. Three guards
  (turn-complete + transcript quiet + busy-duration) ensure the normal
  Stop hook always wins on fast turns; a live turn is never cut short.

## [0.4.4] - 2026-05-22

### Security
- **Blocked Bash reads of aipager's own config/state dirs.** The
  path-deny boundary only inspected the Read/Glob/Edit tools, so a
  `user`-role Telegram session could `cat ~/.config/aipager/aipager.yaml`
  (or `~/.local/{share,state}/aipager/...`) via the **Bash** tool and
  exfiltrate the bot token + scopes — the dirs contain no "claude"
  substring, so the nested-claude pattern didn't catch them. Added bash
  patterns denying any command that references those dirs.

### Added
- **Opt-in real-Claude end-to-end safety suite** (`tests/e2e/`, run with
  `pytest -m e2e`) that reproduces a Telegram-driven turn without
  Telegram and verifies the safety boundary against real Claude —
  enforcement, sticky turn-block, origin/owner/admin handling, role
  deny/allow lists, clean session halt, and `/whoami`. Excluded from the
  default suite + CI.

## [0.4.3] - 2026-05-20

### Security
- **Fixed a safety-boundary bypass for Telegram-driven sessions.** Three
  issues let a non-owner work around the hard-safety boundary:
  - The hook detected prompt origin from the *last* `type:"user"`
    transcript entry, but Claude records tool-results as `type:"user"`
    too — so only the **first** tool call per turn was enforced; every
    later call was misread as terminal/unrestricted. Origin is now
    derived from the last genuine user prompt (tool-results skipped).
  - Even with that fixed, a blocked command could be reworded to dodge
    the matcher (e.g. a `cla*-code` glob). A block is now **sticky for
    the whole turn**: once any tool call is denied, every later tool
    call that turn is denied too, until the next user prompt.
  - The session now **halts cleanly** on a block (interrupt + spinner
    cancelled + back to IDLE) instead of letting Claude keep retrying.
  - Deny reasons no longer echo the matched regex (which an agent could
    read to craft a dodge); the pattern is logged server-side only.

### Fixed
- **Test suite passes on Python 3.10 / 3.11 again** (CI was red).
  A `_read_statusline` test subclassed `pathlib.Path`, which is
  unsupported on ≤3.11 (`AttributeError: ... has no attribute
  '_flavour'`); it now uses a Path factory like its sibling tests.
  Test-only — no runtime behavior change from 0.4.1.

## [0.4.1] - 2026-05-20

### Fixed
- **Pinned status dashboard no longer crashes without a single
  configured chat.** `_maybe_update_bot_name` did `int(CHAT_ID)`
  unconditionally; under multi-scope (v2 retires `config.env`, so
  `CHAT_ID` is empty) that raised `ValueError`. The single-chat pinned
  dashboard is now skipped whenever there's no single chat (multi-scope
  or empty `CHAT_ID`), mirroring the existing team-mode skip.

## [0.4.0] - 2026-05-20

### Multi-scope mode

One daemon now serves **multiple Telegram chats at once** — any mix of
1:1 DMs and group chats — with multiple users, per-user roles, and a
hard safety boundary around Telegram-driven sessions. The old
"personal vs team" split is gone: a solo install is just one DM scope,
and you grow into groups/extra people additively, never by switching
modes. Existing installs migrate automatically (see *Changed*).

#### Added
- **Scopes.** A *scope* is a Telegram chat (DM or group) plus its
  members. The bot serves every configured scope concurrently and
  keeps them isolated — `/status`, `/resume`, `/new`, the `/` command
  menu, and the keyboard each show **only the calling chat's**
  sessions. A label like `dev` can be reused across scopes without
  collision.
- **Roles + policy.** Built-in roles `owner` / `admin` / `user` /
  `read_only`, plus arbitrary **custom roles** with their own
  allow/deny lists, path rules, and bash patterns. Roles + safety live
  in a user-owned `~/.config/aipager/policy.yaml` (and `policy.d/*.yaml`)
  that the wizard **never overwrites**.
- **Hard safety boundary** for Telegram-driven tool calls, enforced at
  `PreToolUse`: no reading other users' transcripts or aipager's
  config, no nested `claude`, no `--append-system-prompt` / `--resume`
  flags, no `sudo` / `rm` on protected paths. Blocks are surfaced in
  chat ("🛑 Blocked by safety policy"). Terminal-driven sessions stay
  unrestricted; the `owner` role bypasses everything.
- **Per-user identity.** Free-text prompts are prefixed with a
  `[via Telegram · @label · role:…]` marker so Claude knows who is
  driving, and each session gets a `SESSION.md` roster read into its
  system prompt at launch.
- **`/whoami`** — shows your resolved member, role, and **effective**
  deny/allow list (the merged scope ∪ role ∪ per-user result).
- **`aipager doctor --safety-check`** — renders the active safety
  policy (protected paths, bash patterns, per-role flags).
- **`aipager policy validate`** — lints `policy.yaml` / `policy.d`
  (unknown keys, bad regexes, undefined role references) without
  mutating anything.
- **Scope-attributed audit trail.** Each inbound action records who,
  what, in which scope, and whether it was denied (+ reason); owner
  safety-bypasses are flagged. Service logs prefix each event with its
  scope label. The audit log stays operator-only (never sent to chat).
- **Resilient wizard.** Adding a group is incremental — each member is
  drafted to `~/.config/aipager/.wizard-draft.json` as you go, so a
  crash or Ctrl-C offers a Resume/Discard on the next run and never
  loses already-committed scopes.

#### Changed
- **`aipager config` rebuilt around scopes.** First run asks **no mode
  question** — it connects you to your bot, auto-captures your DM, and
  (after an explicit confirmation) makes you `owner`. No `policy.yaml`
  is created on a solo install. Re-running opens a scope list editor:
  add a group / add a person, edit scopes + members, test reachability,
  and a read-only **View policy**.
- **Config format v2.** The wizard now writes
  `~/.config/aipager/aipager.yaml` (bot token + scopes + members).
  Existing v1 installs (`config.env` / `team.yaml`) **migrate
  automatically** on the first daemon start after upgrade — the old
  files are backed up, then retired once v2 loads cleanly. Running
  `aipager config` on an un-started v1 install upgrades it in place.
- **Session enumeration is scope-bounded** — no command surfaces
  another scope's sessions, and the `/` autocomplete is registered
  per-chat via `BotCommandScopeChat`.

#### Security
- Closes the Telegram-driven **self-modification** and **cross-user
  transcript snooping** risks: a non-owner Telegram session can no
  longer read `~/.claude/**`, edit aipager's config, resume another
  user's session, or escalate via a nested `claude` invocation. The
  `owner` grant (full god-mode from Telegram) is gated behind an
  explicit wizard confirmation and audit-logged.

#### Removed
- The **personal / team mode toggle**. Both are now expressed as
  scopes (a DM scope with one member, or a group scope); they coexist.

#### Known limitations
- **Observer bots are a global firehose** — they mirror events from
  every scope with no per-scope filtering. Configure one only if you
  trust it to see all scopes.
- Safety is **pattern-based on a shared filesystem**, not a container
  sandbox — adequate for the trust model (operators allow-list people
  they'd hand shell access), but not a hard kernel boundary.

## [0.3.19] - 2026-05-18

### Fixed
- **Multi-line `friendly_warn` panels no longer collapse off-screen.**
  Long warnings (e.g. the "couldn't resolve `@handle`" hint) are now
  passed to `warn_block` as separate lines so Rich renders them as a
  proper multi-row body instead of a single-line panel title that
  overflows the terminal width.
- **Manual add-user has Retry / Switch-to-auto / Cancel choices on
  failure** (mirroring the auto-detect path). Admins can bail out of
  a stuck `@handle` resolution loop without abandoning the whole
  wizard.

### Changed
- **First-run flow saves `config.env` right after the chat-id step**
  (was: at the very end). A Ctrl+C anywhere afterwards keeps token
  + chat-id intact; re-running `aipager config` falls into the edit
  flow instead of restarting from scratch.
- **`team.yaml` is now written incrementally** — after every
  successful user-add and after the deny-rules picker. Partial
  team-mode setup survives Ctrl+C; re-entry's current-config panel
  shows what's already been saved.
- **`aipager config` edit menu gains "Re-install Claude Code
  hooks"** — exposes the existing `settings.json` patch step so
  admins who bailed out before that ran can complete the wiring
  without re-doing the whole setup.

## [0.3.18] - 2026-05-18

### Changed
- **Clearer hints when `@handle` add-user fails.** The failure
  message now explains the Telegram constraint (no
  username → user_id lookup) AND tells the admin both ways the
  user can become resolvable: DM the bot (tap /start) or mention
  the bot in the group. Same updated wording in the auto-detect
  prompt.

## [0.3.17] - 2026-05-18

### Fixed
- **`@handle` add-user actually works.** 0.3.16's `@handle`
  resolution relied on Telegram's `getChat?chat_id=@username`,
  which only resolves channels / supergroups — not individual
  users. The wizard now falls back to scanning recent
  `getUpdates` for a message whose `from.username` matches.
  Works for any group member who's sent at least one message
  the bot has seen (which in a group with privacy-on, includes
  any mention of the bot or reply to one of its messages).
  Failure message now points at the real fix ("ask the user to
  send any message in the group, then retry").

## [0.3.16] - 2026-05-18

### Changed
- **`aipager config` add-user accepts `@handle` or numeric id.**
  Paste either `12345` or `@bob_example` (or bare `bob_example`)
  in the manual flow — the wizard resolves via Telegram's
  `getChat` and shows `✓ Resolved @bob_example → id=12345`.
  Non-private chats (channels, bots) are rejected with a clear
  message.
- **Label is now optional in the add-user flow.** The prompt
  defaults to the resolved Telegram username (lowercased). Hit
  Enter to accept, or type a custom label. Same default behaviour
  applies in both the manual and auto-detect paths.

## [0.3.15] - 2026-05-18

### Fixed
- `aipager config` step `[2/?]` (Personal vs Team picker) crashed
  with `Invalid 'default' value passed` because the wizard passed
  the choice **title** as the `questionary.select` default instead
  of the matching `value`. The picker now correctly defaults to
  Personal. First-run installs on 0.3.14 hit this every time —
  upgrade to 0.3.15 to get past step 2.

### Changed
- `docs/architecture.md` mermaid diagram syntax fixed. The
  bidirectional-with-label edge (`Sock <-- datagram -- Hooks`) was
  malformed and mermaid v11 surfaced it as a "Syntax error in
  text" banner on the docs site. Cleaned up `<br/>` → `<br>` and
  removed HTML entities that don't survive react-markdown's
  passthrough.

## [0.3.14] - 2026-05-18

### Added
- **Live reload of `team.yaml` via SIGUSR1.** Add-user / remove-user
  / change-role / edit-rules / switch-to-personal all signal the
  running daemon to re-read `team.yaml` without restarting — no
  more disrupting active sessions to tweak the allow-list. Manual
  `kill -USR1 $(pgrep -f 'aipager start')` works too. Malformed
  reloads log a WARN and keep the previous in-memory team, so a
  typo can't lock you out.
- **Auto-detect Telegram user IDs** in the add-user flow. Pick
  Auto-detect → ask the new member to mention `@bot` → wizard
  captures their id + Telegram handle and suggests the handle as
  the default label. Skips the "ask your teammate to look up their
  user id" round-trip.
- **`aipager config` edit menu.** Re-running `aipager config` on
  an existing install no longer overwrites everything. The wizard
  detects existing config and opens an edit menu: add / remove a
  user, change a user's role, edit `deny_tools` rules, switch
  between Personal and Team modes (with an archived backup of the
  old `team.yaml`), refresh the bot token, or run the full setup
  again. First-run flow is mode-first now — Personal vs Team is
  picked right after token verification so the chat-id prompt asks
  for the right kind of id (group vs DM), no more double-prompting.
- **`aipager doctor` team check.** New `check_team` validates
  `team.yaml` against `CLAUDE_TG_CHAT_ID`, warns when no admin is
  present or `rules.deny_tools` is empty, and FAILs when the
  configured chat id doesn't match the team's group id (the
  daemon would otherwise filter every message away as off-chat).
- **Team / group mode.** Configure
  `~/.config/aipager/team.yaml` (via `aipager config` → Team) to
  run the bot in a Telegram group with multiple developers.
  Allow-list of Telegram user IDs gates every action; roles
  (`admin`, `developer`, `read_only`) define what each user can do;
  optional `rules.deny_tools` auto-rejects denied tools without
  prompting (unless the session's last driver is an admin). All
  permission decisions land in the audit log with the deciding
  user's identity (`user_id`, `username`, `display_name`). Setup
  wizard surfaces a hard-stop warning before team mode is enabled —
  adding a user grants them code-execution rights on the host.
  Personal-mode installs (no team.yaml) are unaffected. See
  [docs/groups.md](docs/groups.md).

## [0.3.13] - 2026-05-18

### Added
- **Docker image** at `ghcr.io/dev-aly3n/aipager` — self-contained
  workstation (python + node + `claude` + `dtach` + aipager) for
  cloud / NAS / Pi deployments. Multi-arch (amd64, arm64). Built and
  pushed on every release tag. Mount `~/.claude` + a config volume
  + your workspace; see README.
- **Reference docs** under [docs/](docs/) — architecture (with a
  Mermaid component diagram), hook event reference, bot command
  reference, troubleshooting runbook, security model. The upcoming
  `aipager.run/docs` site renders directly from these files.
- **Nix flake** at the repo root. `nix run github:dev-aly3n/aipager`
  builds aipager from source against pinned nixpkgs (Python 3.12 +
  python-telegram-bot + rich + questionary + system dtach). Suitable
  for NixOS / nix-darwin / nix-on-Ubuntu setups. `claude` and
  optional voice extras stay out-of-tree.
- **Arch User Repository** — `yay -S aipager`. PKGBUILD lives at
  [`packaging/aur/`](packaging/aur/); same file mirrors to
  `aur.archlinux.org/aipager.git` per release. System `dtach` and
  `python-telegram-bot` come from pacman; `claude` installs via npm
  separately.
- **Snap** — `snap install aipager`. Strict-confinement snap that
  bundles python + node + `claude` + `dtach` + aipager into one
  package, so the daemon and claude code share the same sandbox.
  Workspace must live under `~/`. Manifest at
  [`packaging/snap/`](packaging/snap/).

## [0.3.12] - 2026-05-18

### Added
- **Voice messages → transcript → injected prompt.** Send a voice
  message in Telegram, the daemon downloads the .ogg, runs
  `faster-whisper` locally (no cloud, no API key) and injects the
  transcript into the active session as if you'd typed it. Shipped
  behind an optional `aipager[voice]` install extra — default install
  is unchanged (~3 MB on disk). Adding the extra pulls
  `faster-whisper`, `ctranslate2`, `onnxruntime`, `numpy`, `av`,
  `tokenizers` and `huggingface-hub` (~200 MB total on disk) plus a
  one-time ~74 MB model download on first use (cached under
  `~/.cache/huggingface/hub/`). Tunable via `AIPAGER_WHISPER_MODEL`
  (default `base`).
- **Install the voice extra from Telegram.** When a user sends a
  voice message and the extra isn't installed, the bot replies with
  inline `[📦 Install voice] [Cancel]` buttons. Tapping Install runs
  `uv tool install --reinstall 'aipager[voice]'` (or the pipx
  equivalent), streams progress back as message edits, and follows
  up with a `[🔄 Restart daemon now]` button. For Homebrew,
  editable and unknown installs the button falls back to
  `python -m pip install --upgrade faster-whisper` into the daemon's
  Python interpreter. The restart button always works — service
  units use systemctl / launchctl; everyone else spawns a detached
  replacement and SIGTERMs the current daemon so it picks up the
  new module without terminal access. Lets the user enable voice
  from their phone without SSH access. Same Telegram chat-id filter
  — only the configured user can trigger.
- **Write / Edit diff preview in Telegram.** When claude calls
  `Write` or `Edit`, the daemon sends a separate message threaded
  under the busy message with a unified diff of the change
  (rendered inside `<pre><code class="language-diff">` so Telegram
  colors `+` lines green and `-` lines red on supported clients).
  Output capped at 30 lines / 2000 chars with a "…and N more lines"
  footer. Fire-and-forget — failures fall back to the existing
  tool-history summary. Disable with `AIPAGER_DIFF_VIEW=0`.
- **Customizable keyboard layout** via
  `~/.config/aipager/keyboard.json` (optional file). Each section
  (`templates`, `commands`, `models`) overrides the corresponding
  default; missing sections fall through to the built-ins so
  partial overrides work. Malformed JSON or wrong-shape entries
  fail open — daemon logs a warning and keeps using defaults so the
  keyboard never goes blank. Changes require a daemon restart.
  Schema in the README:
  ```json
  {
    "templates": [{"label": "Deploy", "prompt": "Deploy to staging"}],
    "commands":  [{"label": "Compact", "send": "/compact"}],
    "models":    [{"label": "Sonnet",  "send": "/model sonnet"}]
  }
  ```
- **Live cost delta in the busy message.** The "Working…" header
  now appends `· 💰 $0.04` (and `(N agents)` if subagents fired this
  turn) so you can see the cost of the *current* claude turn at a
  glance, refreshed via the existing busy-message edit loop. Reset
  on every BUSY transition so the number is "this turn", not
  lifetime.
- **Multi-session pinned status.** The pinned message at the top of
  the Telegram chat now shows every live session, not just the most
  recently active one. Top line = currently active (model · context%
  · cost), additional lines list the others with their status
  (idle/busy/waiting) so a power user with 3-5 sessions has a
  proper dashboard pinned at all times.
- **Subagent count rollup.** When a session spawned subagents this
  turn, `(N agent)` / `(N agents)` is appended to the cost display
  (busy message and IDLE summary). Helpful to spot expensive
  delegation patterns. Claude doesn't expose per-subagent cost
  breakdowns in the statusline payload, so we count subagents
  instead — the cost itself already includes everything they did.
- **Audit log on disk** at `~/.claude/aipager-audit.jsonl`. Every
  Allow / Deny / Continue tap and every `AskUserQuestion` submit
  appends one JSON record with ISO timestamp, session, action, tool,
  and summary. Best-effort write — if the disk is full or the path
  is unwritable the daemon logs at WARNING and keeps running. Pair
  with the in-chat audit reply added in 0.3.x for a complete trail:
  one record on disk, one message in chat per decision.
- **Audit reply in chat after Allow / Deny.** When you tap Allow,
  Deny, Continue, or answer an `AskUserQuestion`, the bot now leaves
  a small reply threaded under the busy message:
  `✅ [jim] · Allowed · Bash: ls -la /tmp`. Scrolling back tells you
  exactly which permission decisions you made on which session.
- **`/clearqueue` Telegram command.** Drops every queued prompt for
  the currently active session without interrupting the running task
  (which `/stop` would). Replies with the count cleared, or
  "Nothing to clear" when the queue is already empty.
- **Truncation hint footer.** When the IDLE response is long enough
  to spill into a `.txt` attachment, the inline summary now ends with
  `📎 Full response attached below ↓` so the user doesn't miss the
  attachment.
- **Real retry-after seconds.** `_detect_api_error` now extracts
  `retry-after`/`wait X seconds`/`X second cooldown` hints from
  Anthropic rate-limit errors. The friendly message reads
  "Rate limit hit. Wait 60s before retrying." instead of the generic
  "Wait a moment".
- `pending_queue` for each session is now capped at 50 entries. When a
  session is BUSY and the user sends a 51st message, they get back
  `⚠️ Queue is full (50 pending) for [jim]. Tap stop or wait for the
  current task to finish.` instead of the daemon silently growing the
  in-memory queue forever. Applies to text replies, file uploads,
  template injections, and `/new <name> <initial prompt>`.
- Queue entries now carry a wall-clock timestamp; entries older than
  24 h are dropped at daemon-load time (so a daemon down for days
  doesn't suddenly flush stale prompts when a session goes IDLE).
- INTERACTIVE-state watchdog: if a session sits in INTERACTIVE with no
  hook activity for >5 min (tunable via `AIPAGER_INTERACTIVE_TIMEOUT`
  env var, in seconds), the session_monitor auto-demotes it to BUSY
  and clears `pending_permission`. Catches the case where Claude Code
  crashed mid-permission-prompt and the user can never respond.
- Subagent garbage collection: entries in `active_subagents` whose
  Stop hook never arrived are dropped after 1 h
  (`AIPAGER_SUBAGENT_TTL`).
- `TruncationFailed` sentinel exception raised by `_send_with_retry`
  after 2 unsuccessful truncations on a "message too long" response;
  the IDLE-notification path catches it and falls back to a document
  send. Closes a theoretical infinite-loop where HTML entity
  expansion could make truncated text exceed the limit again.

### Changed
- **`/kill <label>` now requires a two-tap confirmation.** Sends
  `⚠️ Kill session [jim]? This will terminate the running claude
  process.` with inline `[💀 Kill]` / `[Cancel]` buttons instead of
  destroying the session immediately. One mistype on a phone no
  longer wipes a session. The implicit-confirmation flow when
  `/kill` is sent with no label (which shows a picker) is unchanged.
- **File-too-big upfront warning.** Files larger than the Telegram
  bot API's 20 MB download cap are now rejected with a friendly
  `⚠️ File is X MB. The Telegram bot API caps file downloads at
  20 MB.` message before the daemon attempts the download, instead
  of failing with a vague "Failed to download file".
- `tool_history` now caps at 200 entries per session. Older entries
  are dropped from the front on each append, and any `history_idx`
  reference stored in `active_subagents` is shifted accordingly so
  subagent bookkeeping stays correct after trimming.
- `_send_busy_and_animate` is now serialized per session via an
  `asyncio.Lock`. Closes the race window where two concurrent callers
  (e.g. a Telegram message handler and a `UserPromptSubmit` hook
  arriving within microseconds) could both pass the `busy_msg_id is
  None` check and both send. The synchronous-sentinel pattern is kept
  as a fast-path defence inside the lock.
- `_handle_callback` now eagerly acknowledges Telegram callback
  queries with an empty `query.answer()` before any async work. Long
  handlers no longer cause the inline-keyboard spinner to hang for
  seconds; all subsequent `query.answer(text)` toast calls go through
  a `_safe_answer` helper that swallows
  `BadRequest("query is too old")` if Telegram already considered the
  query answered.
- `TelegramBot.stop()` now cancels and awaits every running
  per-session animation task before tearing down the python-telegram-bot
  Application, eliminating "Task was destroyed but it is pending"
  warnings on shutdown.
- `recover_sessions` (which cleans up orphaned BUSY messages after a
  daemon restart) now distinguishes failure modes instead of
  swallowing every exception with `except Exception: pass`. Outcomes
  per session: `edited` (success), `vanished` (user deleted the
  message — Telegram says "message to edit not found"), `too_old`
  (>48 h since the message was sent — Telegram refuses edits with
  "message can't be edited"), `blocked` (bot was blocked by the
  user — stops retrying remaining sessions), `flooded` (transient
  Telegram rate-limit — skipped, next hook will refresh the BUSY
  message anyway), or `error:<short>`. A single summary line lands
  in the daemon log per startup, e.g.
  `recovered 3 sessions: 2 edited, 1 vanished`, so `aipager logs`
  shows the outcome of the most recent restart at a glance.

### Added
- New `aipager update` subcommand. Auto-detects whether aipager was
  installed via uv tool, pipx, or Homebrew (in that order) and runs
  the matching upgrade command. uv path passes `--refresh` to force
  the PyPI index cache to refresh (which has bitten users minutes
  after a new release). Friendly error when no known installer is
  in charge (e.g., `pip install --user` setups).
- New `aipager uninstall [-y|--yes]` subcommand. Stops the daemon
  (service or foreground), removes `~/.config/aipager`,
  `~/.claude/aipager-sessions.json`, `/tmp/aipager.sock`, all
  `/tmp/claude-dtach-*.sock` and `/tmp/claude-status-*.json`, then
  uninstalls the binary via the installer that owns it. Macros only:
  also removes `~/Library/LaunchAgents/com.aipager.daemon.plist`
  and `~/Library/Logs/aipager.log`. Does **not** touch Claude Code's
  `settings.json` or any `.bak.*` backups. Confirms by default; `-y`
  skips the prompt.
- New `aipager session ls` (alias `session list`) subcommand. Lists
  live dtach sessions with their status, model, context %, cost, and
  queue depth. Default hides GONE sessions; `-a` / `--all` includes
  them. `--json` for scripts. Shares its renderer with `aipager
  status`.
- New `aipager session kill <name>` subcommand. Terminates the
  matching dtach session. Confirms by default; `-y` / `--yes` skips
  the prompt. Friendly error when the named session doesn't exist.
- `aipager session` now reserves `ls`, `list`, `kill` as subcommand
  verbs — `_validate_name` rejects them with a clear message so
  collisions can't happen.
- New top-level `aipager status` subcommand. Prints a fast (<100 ms)
  snapshot of the daemon (up/down + bound chat), every known session
  (label, status, model, context %, cost, queue depth), and the
  aggregate cost. Rich table when stdout is a TTY, padded plain text
  otherwise, and `--json` for scripts. All data comes from local
  files (`/tmp/aipager.sock` probe, `/tmp/claude-dtach-*.sock`,
  `~/.claude/aipager-sessions.json`, `/tmp/claude-status-*.json`) —
  no Telegram API calls. Exit codes: 0 daemon up, 1 daemon down,
  2 config missing.
- New top-level `aipager logs [-f|--follow] [-n N|--lines N]`
  subcommand. Tails the daemon's journald entry on Linux or
  `~/Library/Logs/aipager.log` on macOS, with `tail`-style flags.
  Default shows the last 100 lines and exits; `-f` follows after the
  initial dump.
- When no log source is reachable (service not installed, daemon
  running in a foreground terminal), `aipager logs` and
  `aipager service logs` now print a friendly hint pointing at
  either `aipager service install` or a manual redirect
  (`aipager start > ~/aipager.log 2>&1 &`).

## [0.3.11] - 2026-05-17

### Added
- Two new Commands-submenu buttons:
  - **Init** (`/init`) — generates `CLAUDE.md` for a fresh repo.
  - **Security review** (`/security-review`) — scans the pending diff
    for vulnerabilities. Designed for remote one-tap review.
- Three new Templates-submenu buttons:
  - **Write tests** ("Write tests for the changes")
  - **Explain plan** ("Explain your plan before making changes")
  - **Update memory** ("Update CLAUDE.md with what you learned")
- README footnote explaining that the Model submenu's `sonnet` /
  `opus` / `haiku` / `opusplan` aliases resolve to different versions
  on Bedrock and Vertex than on the Anthropic API.

### Fixed
- `TypeError: type NoneType doesn't define __round__ method` from the
  statusLine hook when Claude Code's payload contains explicit
  `"context_pct": null` (early ticks before tokens have been counted).
  `dict.get(key, 0)` only substitutes the default when the key is
  missing — an explicit null falls through. Now guarded with
  ``msg.get("context_pct") or 0`` (same fix for `total_output`,
  `lines_added`, `lines_removed`).
- Fresh-install bots no longer show stale `/jim` / `/john` (etc.) in
  Telegram's slash-command menu. Telegram caches `setMyCommands`
  server-side per bot token, so a daemon that ran against this bot
  earlier could leave session-named slash commands behind even after
  full reinstall. The daemon now force-syncs commands on its first
  startup of each run, clearing any stale entries.
- The persistent keyboard (Templates / Commands / status / stop /
  kill) now appears immediately when the daemon starts with no
  sessions yet, instead of only after the first session is created.
  Caused by the same short-circuit — both symptoms had one fix.

## [0.3.10] - 2026-05-17

### Changed
- **Breaking:** `aipager session` no longer accepts the aipager-specific
  shortcuts `-y` and `--resume`. Pass claude's own flags through the
  REMAINDER instead — they were always supported there, the shortcuts
  were just a confusing parallel vocabulary:
  - `aipager session jim -y` → `aipager session jim --dangerously-skip-permissions`
  - `aipager session jim --resume` → `aipager session jim --continue`
  - Native claude flags like `--resume <session-id>` now work without
    colliding with aipager's own `--resume`.
- Telegram `/new` no longer defaults to `--dangerously-skip-permissions`.
  By default the new session runs with claude's normal safety checks.
  Prefix the name with `!` to opt in (e.g. `/new !dev fix the bug`).
  Matches claude's native behavior; the launch status message shows
  `(unsafe)` when the flag was used so you can tell at a glance.

### Fixed
- Replies to a session's bot message could be silently dropped or routed
  to the wrong session. Three causes, all fixed:
  - **Untracked busy/Thinking messages.** Only IDLE response messages
    were registered in the routing map; busy and dashboard messages
    weren't, so replying to them didn't find the source session.
    `_send_busy_and_animate` now calls `track_message` after sending.
  - **Text-recovery fallback for old messages.** Replies to bot
    messages that are no longer in the in-memory map (after a restart
    or after the cap evicts them) are now matched by scanning the
    message text for a known session label
    (`"⚙️ jim · Thinking…"`, `"📌 jim · …"`, `"[jim] · …"`, etc.).
    Only an unambiguous single match counts; otherwise we fall back to
    the last-active session.
  - **Silent drop.** When no session could be resolved at all, the
    daemon used to `return` without any feedback. It now sends
    `⚠️ I don't know which session this is for. Pick one with /<label>
    or the keyboard.` so the user knows the message wasn't lost in
    space.
- Bumped the persistent message-id cap (`_MAX_MSG_MAP`) from 100 to
  1000 so the lookup map survives longer conversations.

### Added
- `aipager help` subcommand. Bare `aipager help` prints the same
  top-level usage as `-h`, and `aipager help <subcommand>` (e.g.
  `aipager help session`) prints that subcommand's specific help.
  Unknown topics fail with a friendly listing of available
  subcommands. Closes a small DX gap where users typed `aipager help`
  out of habit and got an argparse parse error.

## [0.3.9] - 2026-05-17

### Added
- New `aipager.ui` module — single source of truth for console output,
  theme, and TTY/color detection. Backed by `rich`. Honors `NO_COLOR`,
  `FORCE_COLOR`, `CLICOLOR=0`, `CLICOLOR_FORCE`, and `TERM=dumb`.
  Daemon and hook scripts keep their plain logging untouched so
  journald and Claude-Code stdout stay scrapeable.
- New dependencies: `rich >= 14, < 16` and `questionary >= 2, < 3`.
  Combined disk footprint ~2.5 MB; both pure Python.

### Changed
- All user-facing errors and warnings now render as **bordered panels**
  in red/yellow when stdout is a TTY, with the issue-tracker link
  highlighted as a clickable path. Off-TTY (CI, logs, pipes) they
  degrade to the same plain-text block as before, so the existing
  test assertions and log-scraping patterns keep working.
- `aipager doctor` renders the check list as a **rich table** with
  coloured ✓/⚠/✗ markers, a "Suggested next steps" list of fixes, and
  a footer summary (`7 ok · 1 warn · 1 fail`). Falls back to padded
  plain text off-TTY.
- `aipager config` is **redesigned around `questionary`**: each prompt
  shows a cyan `?` glyph and is rewritten in place to a green `✓
  Question … Answer` line after commit, matching the
  `create-next-app` / `pnpm init` aesthetic. The chat-id step is now
  an arrow-key choice ("Auto-detect" vs "Paste manually") instead of
  the press-Enter-or-paste convention. Long-running Telegram API
  calls (`getMe`, `getUpdates`, `sendMessage`) are wrapped in dotted
  spinners so the terminal never appears frozen. Setup completes with
  a green-bordered panel showing the three next commands
  (`aipager start`, `aipager session dev`, `aipager doctor`).
- `aipager session <name>` now shows a `→ starting <session>` step
  line, a "spawning dtach + claude…" spinner during launch, a
  "waiting for socket to appear…" spinner during the post-spawn
  poll, and a green `✓ session ready` line before attach. Reattach
  prints a single dim `→ reattaching to <session>` instead of the
  prior plain text.
- `aipager service install` now prints a `Installing aipager.service
  (systemd-user)` step header, then a green ✓ line for each
  checkpoint (wrote unit, daemon-reload, enable+start). The
  post-install summary lines are dim-prefixed (`status:`, `logs:`,
  `stop:`) so the actionable command is the focal point.

### Added
- New `aipager doctor` subcommand prints a ✓ / ⚠ / ✗ health-check
  table covering: Telegram config, bot-token validity, chat
  reachability, `claude` and `dtach` binaries, hook scripts on PATH,
  `~/.claude/settings.json` schema, daemon liveness via a socket probe,
  and whether the systemd/launchd service unit is installed. Each
  failing row prints a one-line suggested fix. Idempotent — never
  sends Telegram messages or mutates configuration.
- New module `aipager.errors` centralizes user-facing error formatting:
  `friendly_error()` for ✗ blocks, `friendly_warn()` for ⚠ blocks,
  `install_excepthook()` to catch uncaught exceptions with a
  bug-report URL, and `with_friendly_errors` decorator translating
  common `PermissionError` / `OSError` flavors into actionable messages
  with the affected file path. Every unexpected error now points to
  https://github.com/dev-aly3n/aipager/issues for follow-up.
- `aipager-hook` and `aipager-statusline` honor `AIPAGER_DEBUG=1` —
  set it to log otherwise-silent socket/JSON errors to stderr for
  troubleshooting. Default behavior (silent) is unchanged.

### Changed
- `aipager start` now pre-flights Telegram connectivity (calls
  `getMe` and `getChat` over plain HTTPS with a 15 s timeout) before
  spawning the async daemon. Failures exit with code 2 and an
  actionable message: HTTP 401 → "re-run `aipager config`", "chat not
  found" → "tap Start in https://t.me/<bot>", network errors → "check
  your connection". Previously these surfaced as raw async tracebacks.
- `aipager start` detects an existing daemon on `/tmp/aipager.sock`
  (via UDP probe) and aborts with a clear message if one is already
  listening, instead of silently racing with it. Stale socket files
  with no live owner are unlinked transparently.
- `aipager start` now logs a one-line startup banner
  ("connected as `@yourbot`, will message chat <id>") so it's obvious
  which bot the daemon is bound to.
- `aipager session <name>` validates the session name
  (`[A-Za-z0-9_-]{1,50}`) before doing anything, so spaces, slashes,
  and 200-character names fail fast with a clear message instead of
  cryptic ENOENT from a too-long socket path. The launcher also
  probes the dtach binary (`dtach -V` style health check) and the
  socket (`AF_UNIX` connect probe) before reattaching, so stale
  sockets left by a crashed daemon are cleaned up instead of causing
  `dtach -a` to hang.
- `aipager session` captures and surfaces dtach's stderr / stdout
  on launch failure (instead of "dtach failed to start session" with
  no detail) and runs `claude --version` to diagnose the case where
  the socket never appears.
- `aipager service install` aborts cleanly when systemd-user isn't
  available (container, WSL1, minimal distro) and on macOS when
  `launchctl` isn't on PATH, suggesting `aipager start` under tmux/
  screen instead. The Linux installer also warns when
  `loginctl enable-linger` hasn't been run (service would die at
  logout), backs up existing unit/plist files before overwriting, and
  probes the daemon socket two seconds after enable to detect a
  daemon that came up but crashed.
- `aipager service start/stop/status/logs` precheck that the unit
  file exists and tell the user to run `aipager service install` if
  not, instead of relaying systemctl's "unit not found" error.
- `aipager service` now captures stderr from every `systemctl` /
  `launchctl` invocation and relays it on failure so users see *why*
  a command failed.
- `aipager config` token paste handles surrounding quotes, leading
  "Use this token: …" prefixes, trailing colons, and embedded
  whitespace via a canonical-token regex. HTTP errors from Telegram
  are categorized: 401 → "rejected the token", 404 → "URL is
  malformed", 429 → "rate-limiting", 5xx → "API error, retry";
  pre-HTTP errors (DNS, connect) read "can't reach
  api.telegram.org". `getUpdates` auto-detect distinguishes
  group-chat-only activity from no-activity and prompts the user to
  DM the bot directly. The "chat not found" retry trigger now uses a
  regex tolerant of casing and punctuation variants.
- `aipager config` validates `~/.claude/settings.json` schema before
  mutating it (rejects `hooks` of the wrong type instead of crashing
  with `AttributeError`), explains how to fix JSONC-style comments,
  resolves `aipager-hook` / `aipager-statusline` paths and aborts if
  they aren't on PATH (avoids silently writing broken absolute paths),
  prompts for confirmation before overwriting an existing config with
  a different token, and asks for a `[y/N]` to continue when `dtach`
  or `claude` is missing instead of silently completing a broken
  setup. The wizard also confirms the test-send arrived in Telegram
  before moving on, skips the settings.json backup when the merge
  would be a no-op, and tolerates filesystems that don't support
  `chmod 0600` (warns instead of crashing).
- Daemon's Telegram send paths now treat "Forbidden / bot was
  blocked" as a known failure: a friendly multi-line log explaining
  how to unblock, throttled to one entry per minute so the daemon
  log doesn't flood. The IDLE-response path uses a new
  `_send_with_retry` helper that handles `RetryAfter` and falls back
  to a 4 KB truncation when Telegram says "message is too long".
  Outgoing documents larger than 40 MB are skipped with a one-line
  warning instead of failing the send.
- `cli.py main()` installs a global `excepthook` so any uncaught
  exception is rendered as a friendly block with a link to the issue
  tracker, instead of a raw Python traceback.
- `aipager.preflight` reuses the shared `errors` module's
  formatter — same output, single source of truth.

### Note
- `aipager config` final-step hint mentions only `aipager start`
  (the service flow is still documented in the README).

## [0.3.7] - 2026-05-17

### Added
- `/start` and `/help` commands in the Telegram bot now return a
  friendly welcome message with the list of tracked sessions and
  usage hints, instead of the previous `⚠️ Unknown session: start`.
- `aipager config` now verifies the bot can actually reach your chat
  by sending a test message. If Telegram replies with "chat not
  found" (the user hasn't tapped Start on the bot yet), the wizard
  prints a precise instruction and waits while the user opens the
  bot in Telegram, then retries automatically.

### Changed
- When the daemon fails to send to the configured chat with "chat
  not found", the log now points at the fix
  (`open https://t.me/<bot>`) instead of dumping a 30-line traceback.

## [0.3.6] - 2026-05-17

### Fixed
- Bumped HTTP connect timeouts (10 s → 30 s) so the daemon's initial
  `getMe` call survives slow TLS handshakes through HTTPS proxies or
  VPN tunnels. Affected users got an unhelpful `httpx.ConnectTimeout`
  during `aipager start` on networks where curl with 30 s succeeded.
- `aipager config`'s urllib timeout also bumped 10 s → 30 s for the
  same reason — the wizard's `getMe` could spuriously fail on first
  attempt and report "Token invalid or Telegram unreachable" when the
  real issue was proxy latency.

## [0.3.5] - 2026-05-17

### Fixed
- `aipager config` no longer falsely reports `✗ dtach not on PATH` in
  pipx / uv-tool / brew-venv layouts where the bundled binary lives
  inside the venv but isn't on the shell's PATH. The check now uses
  `dtach_bin.path()` (which knows about the venv layout) before
  falling back to PATH.
- `aipager config` final-step hint corrected: was `claude-dtach dev`,
  now says `aipager session dev`. The `claude-dtach` console script was
  removed in 0.3.2 and the stale hint slipped through.

## [0.3.4] - 2026-05-17

### Added
- Pre-flight checks for `aipager start`, `aipager session`, and
  `aipager service install`. Subcommands now fail fast with friendly
  multi-line error messages (exit code 2) when:
  - Telegram bot token or chat ID is missing
    → `aipager config`
  - The `claude` binary isn't on PATH
    → install Claude Code
  - The aipager daemon isn't running (for `session` only)
    → `aipager start` or `aipager service start`
- New module `aipager.preflight` (with tests in `tests/test_preflight.py`)
  hosts the checks so adding new ones in the future is a one-liner.

## [0.3.3] - 2026-05-17

### Changed
- Renamed `aipager new <name>` to `aipager session <name>`. The behavior
  is the same (open the session, creating if it doesn't exist), but the
  verb no longer falsely implies "always create new" — the command
  reattaches transparently when the dtach session is alive.

### Added
- `aipager session <name> --resume` — when creating a fresh dtach
  session, also pass `--continue` to claude so it loads the most recent
  saved conversation in the current cwd. A no-op when reattaching to an
  existing dtach session (claude is already running there).

## [0.3.2] - 2026-05-17

### Added
- `aipager new <name>` subcommand that creates or reattaches a Claude
  Code session under dtach. Replaces the `claude-dtach` console script.

### Changed
- `claude-dtach` console script removed from `[project.scripts]` —
  the same functionality is now `aipager new` so the user-facing CLI is
  unified under a single `aipager` entry point.
- `dtach` binary discovery now goes through `dtach_bin.path()` first,
  which checks `<sys.prefix>/bin/dtach` before falling back to a PATH
  lookup. This makes `uv tool install aipager` / `pipx install aipager`
  installs work out of the box even though those layouts don't put the
  tool's private `bin/` on the shell's PATH.

### Dependencies
- Bumped `dtach-bin` floor to `>=0.9.1` for the new `path()` semantics.

## [0.3.1] - 2026-05-17

### Changed
- `install.sh` now prefers `uv tool install` over Homebrew, and
  bootstraps `uv` via Astral's installer if no Python tool manager is
  found locally. uv bundles its own Python (python-build-standalone) so
  the install path is immune to Homebrew Python bottle bugs (notably the
  `libexpat _XML_SetAllocTrackerActivationThreshold` symbol mismatch on
  macOS Tahoe).
- README now leads with the `curl … | sh` one-liner and the `uv`
  path; the Homebrew tap is documented as a secondary option with a
  call-out about the Tahoe issue.

## [0.3.0] - 2026-05-17

### Added
- `aipager service` subcommand for cross-platform service management.
  Installs aipager as a systemd-user unit on Linux or a launchd plist on
  macOS, so the daemon survives logout. Subcommands: `install`, `start`,
  `stop`, `status`, `logs`, `uninstall`. Unit/plist always references
  the absolute path of `aipager` resolved via `shutil.which`, so it
  works whether aipager came from pipx, brew, or an editable install.
- `install.sh` one-line installer script. Detects the available installer
  (Homebrew on macOS → pipx → uv tool) and uses whichever is present.
  Available via:
  `curl -fsSL https://raw.githubusercontent.com/dev-aly3n/aipager/main/install.sh | sh`.

### Removed
- `scripts/aipager.service.example` (replaced by the template inside
  `aipager.service`, written by `aipager service install`).

## [0.2.1] - 2026-05-17

### Changed
- README now documents the live Homebrew tap install path
  (`brew install dev-aly3n/tap/aipager`). Replaces the
  earlier "coming in v0.3" placeholder.

## [0.2.0] - 2026-05-16

### Added
- Depend on [`dtach-bin`](https://pypi.org/project/dtach-bin/) so
  `pipx install aipager` pulls in a precompiled `dtach` binary for
  Linux x86_64/aarch64 and macOS x86_64/arm64. No manual system
  package install needed.
- GitHub Actions workflows: `test.yml` (ruff + pytest on Python
  3.10–3.13) and `publish.yml` (build + Trusted Publisher OIDC upload
  on tag push).
- `CONTRIBUTING.md` documenting the local dev setup and release flow.

### Changed
- README leads with `pipx install aipager` as the primary install
  path; `pip install -e .` demoted to a "Developing locally" section.

## [0.1.0] - 2026-05-16

### Added
- `pyproject.toml` with hatchling backend
- MIT license
- README and Changelog
- Console script entry points: `aipager`, `aipager-hook`,
  `aipager-statusline`, `claude-dtach`
- `aipager` CLI with `start`, `config`, `version` subcommands
- `aipager config` — interactive setup wizard that patches
  `~/.claude/settings.json` and writes `~/.config/aipager/config.env`
- XDG-compliant config path (`~/.config/aipager/config.env`) with cwd
  `.env` fallback
- Pure-Python port of the `claude-dtach` session launcher
- Test suite for state machine, markdown→HTML converter, and config loader

### Fixed
- Removed hardcoded transcript directory path that worked on only one
  machine; transcript discovery now scans all project subdirs under
  `~/.claude/projects/`.
