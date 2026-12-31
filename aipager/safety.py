"""Hard-safety policy data for multi-scope mode (Phase A: data only).

This module holds the *built-in defaults* for the Telegram-driven
safety boundary and the role permission profiles. It is intentionally
**data-only** in Phase A — nothing here is consulted at enforcement
time yet. The ``PreToolUse`` hook starts using it in a later phase.

See ``researches/multi-scope-mode/02-security-model.md`` for the
rationale behind every entry.
"""

from __future__ import annotations

import fnmatch
import logging
import os
import re
import sys

from aipager import instance as _instance
from aipager import shell_glob as _shell_glob

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# B1 — no-access paths (block READ *and* WRITE from Telegram).
# These hold other users' data + aipager's own bones. A Telegram session
# has no legitimate reason to touch them.
# ---------------------------------------------------------------------------
DENY_PATHS_NO_ACCESS: tuple[str, ...] = (
    "~/.claude/**",                 # transcripts live in projects/
    "~/.config/aipager/**",
    "~/.local/share/aipager/**",
    "~/.local/state/aipager/**",
    # aipager's own control files in /tmp (roadmap 8.50). The policy
    # snapshot decides this turn's restrictions — a turn that could Write
    # or Edit it could grant itself the owner's bypass — and the notes,
    # status, reply and dtach files feed the daemon. These globs keep the
    # FILE tools (Read/Write/Edit/Grep/Glob…) off them; they do nothing
    # against a shell. The same OS user owns these files, so a turn with
    # Bash can reach them through a spelling no pattern anticipates — the
    # built-in restricted roles are protected by having no shell
    # (CODE_EXECUTION_TOOLS), not by DENY_BASH_PATTERNS. The one exception
    # is a session reading its OWN reply file (enforce passes it as
    # ``readable``), which the reply-to-an-older-message prompt names.
    "/tmp/claude-policy-*",
    "/tmp/claude-notes-*",
    "/tmp/claude-status-*",
    "/tmp/claude-reply-*",
    "/tmp/claude-dtach-*",
    # The daemon's links of Claude Code background jobs to the session
    # parked on each (and its pid map): they decide which session a
    # worker's hooks count for. And each session's recorded exit.
    "/tmp/claude-bgjob-*",
    "/tmp/claude-exit-*",
    # The same seven under an isolated instance's folder
    # (AIPAGER_INSTANCE_DIR), where those files live instead; empty for
    # a normal install. Computed at import with the process env, which
    # the daemon and its hooks share, so their floor lists agree.
) + _instance.protected_globs() + (
    # The hook spill folder beside the control socket (roadmap 8.138): for
    # a moment its files hold other turns' whole prompts, tool inputs and
    # answers. And the flood signals, which name other chats. Present for a
    # normal install too.
    _instance.spill_globs()
)

# ---------------------------------------------------------------------------
# Credential files (roadmap 8.79): keys, tokens and passwords other
# programs keep in the home folder. No access for every role without
# ``bypass_role_denies`` (the built-in ``user`` and ``read_only`` roles,
# a custom role ``policy.yaml`` defines, and the floor an unattributed
# turn runs under); owners and admins keep them. A role default, not part
# of :data:`DENY_PATHS_NO_ACCESS`, so ``policy.yaml`` can still set a
# role's ``deny_paths_no_access`` (which replaces this list for it). Every
# entry is ``~``-anchored: an unanchored pattern would deny every Grep
# and Glob of a restricted turn (see ``_search_violation``).
# ---------------------------------------------------------------------------
CREDENTIAL_PATHS: tuple[str, ...] = (
    "~/.ssh/**",
    "~/.gnupg/**",
    "~/.aws/**",
    "~/.config/gh/**",
    "~/.git-credentials",
    "~/.netrc",
    "~/.docker/config.json",
    "~/.kube/**",
    "~/.config/gcloud/**",
    "~/.azure/**",
    "~/.password-store/**",
    "~/.pgpass",
    "~/.npmrc",
    "~/.pypirc",
)

# ---------------------------------------------------------------------------
# B2 — no-write paths (READ ok, block WRITE). aipager's control socket and
# what else lies beside it that a turn could answer or hold a session up
# with; the operator's own project paths are added in policy.yaml.
# ---------------------------------------------------------------------------
DENY_PATHS_NO_WRITE: tuple[str, ...] = _instance.no_write_globs()

# ---------------------------------------------------------------------------
# Recursive searches and listings of the whole home folder or above
# (roadmap 8.98). Claude Code builds without a Grep/Glob tool (2.1.289 on
# the operator's box) search with ``grep -rn … $HOME`` through Bash, which
# read ``~/.config/aipager`` for an admin: the path patterns below only see
# a command that NAMES aipager's folders. These deny a search or listing
# command whose folder is the home folder (``~``, ``~user``, ``$HOME``,
# ``${HOME}``, ``"$HOME"``), ``/home``, ``/home/<user>`` (``$USER``
# included), ``/Users``, ``/Users/<user>``, ``/root`` or ``/`` (each with
# or without a trailing ``/``, ``/.`` or ``/*``), or ``~/.config`` /
# ``~/.local`` (``/share``, ``/state``), which hold the protected folders.
# The deny reason says to search inside a project folder instead.
#
# What is a folder: the command must be the command word (first in its
# command, after ``;``, ``&``, ``|``, ``(``, a newline, ``sh -c "`` or a
# wrapper such as ``xargs``, ``env`` or ``timeout 5``; a line ending in
# ``\`` goes on to the next), and for the tools
# whose first word is the text to find (grep, rg, ag, ack, fd) that first
# word is the text, not a folder, unless ``-e``/``-f`` gives the text
# (and then the word right after a lone ``-e``/``-f``/``--regexp``/
# ``--file`` is a text, never a folder; in a cluster such as ``-rne`` it
# is still read as a folder). So
# a project search FOR a home path (``grep -rn "$HOME" src``,
# ``rg -n '/Users/' .``) and ``find . -path '/home/*'`` are not denied.
# Quoted text the shell does not expand (``'~'``, ``'$HOME'``) is never a
# folder. A search inside a project (``grep -r x ~/proj``, ``rg x src/``,
# ``find . -name y``) is not touched.
#
# Best effort, like every Bash pattern: a regex sees words, not what the
# shell will do. Not caught, for example: a search with no folder, or
# ``.`` or ``..``, run from (or below) the home folder
# (``cd ~ && grep -r x .``), a folder spelled through another variable or a
# glob (``H=~; grep -r x $H``), a path written out in full that is not
# under /home, /Users or /root, a wrapper not listed below
# (``sudo -u bob grep …``, ``\grep``). Known false positives: an option
# that takes a separate value before the text (``rg -t py "$HOME" .``,
# ``grep -rn -A 3 "/home/x" src``: ``py`` and ``3`` read as the text),
# and a command quoted inside another command's text (``echo "a; rg x
# ~"``), since a separator inside quotes may start a ``bash -c`` command.
#
# Cost: each pattern starts only at a command word, then reads that one
# command (never past ``;``, ``&``, ``|`` or a bare newline outside
# quotes, a quoted string as one unit). No repetition is ambiguous (each
# repeated unit starts with a different character), so there is no
# exponential backtracking. Real commands take milliseconds (a 270 KB
# heredoc about 0.02 s per pattern); input crafted so that commands start
# inside quotes is quadratic (40 KB about 3 s), which only delays the
# answer. tests/test_bash_search_floor.py times long and adversarial
# commands.
# ---------------------------------------------------------------------------

#: A space between two words of one command (a backslash-newline joins
#: the next line).
_SP = r"(?:[ \t]|\\\n)"
#: One unit of a word: a plain character, an escaped one, or a whole
#: quoted string (so a ``|`` inside ``"a|b"`` does not end the command).
_UNIT = r"""(?:[^\s;&|()<>`"'\\]|\\[^\n]|'[^'\n]*'|"[^"\n]*")"""
#: One unit of a single command: a word unit, a space, or a redirection
#: (which ends a word). A parenthesis or a backquote ends the command.
_SEG = rf"(?:{_UNIT}|{_SP}|[<>])"
#: Where a word ends.
_WORD_END = r"(?=[\s;&|()<>`]|\\\n|$)"
#: A whole word that is not an option (the lookahead keeps it whole).
_WORD = rf"(?!-){_UNIT}+{_WORD_END}"
#: Options before the first word.
_OPTS = rf"(?:{_SP}+-{_UNIT}*)*"

#: Commands that run the next word as a command, with their own options
#: (``xargs -0``, ``timeout 5``; ``env A=1`` is ``env`` then a setting),
#: and shell keywords
#: (``if``, ``then``, ``!``, ``{``).
_WRAP = (r"(?:sudo|doas|xargs|env|nice|nohup|time|command|exec|builtin"
         r"|timeout|stdbuf|ionice|watch|if|then|do|else|elif|while|until|!|\{)")
_WRAP_ARG = rf"(?:-{_UNIT}*|\d{_UNIT}*)"
#: A variable set for the command alone: ``LC_ALL=C grep …``.
_ASSIGN = rf"[A-Za-z_]\w*={_UNIT}*{_SP}+"
#: A shell running a quoted command: ``bash -c "``, ``sh -lc '``, also
#: with escaped quotes inside another one (``bash -c "bash -c \"...\""``).
_SHELL_C = rf"""(?:ba|da|z|k)?sh(?:{_SP}+-[A-Za-z]+)+{_SP}+\\*["']{_SP}*"""
#: Where a command word starts (the start, or after ``;``, ``&``, ``|``,
#: ``(``, a backquote or a newline that does not continue a line), then
#: variables set for it, wrappers (``{ `` is one) and a path
#: (``/usr/bin/``). Outside quotes, only characters that also end a
#: command start one, so no two scans overlap.
_CMD = (r"(?:^|(?<=[;&|(`])|(?<!\\\n)(?<=\n))"
        rf"{_SP}*(?:{_WRAP}(?:{_SP}+{_WRAP_ARG})*{_SP}+|{_SHELL_C}|{_ASSIGN})*"
        r"(?:[\w.~+-]*/)*")


def _command(names: str) -> str:
    """One of ``names`` as the command word (``/usr/bin/find`` counts,
    ``--find-renames``, ``ls-tree``, ``find.py`` and ``find/x`` do not)."""
    return rf"{_CMD}(?:{names})(?![\w./-])"


#: One user name in ``/home/<user>`` or ``/Users/<user>``.
_USER = r"""(?:[^/\s"'`;&|()<>$]+|\$\{?(?:USER|LOGNAME)\}?)"""
#: The home folder as a path: ``/home``, ``/home/<user>``, ``/Users``,
#: ``/Users/<user>`` or ``/root`` (quoted or not, the shell reads it so).
_HOME_PATH = rf"(?:/home(?:/{_USER})?|/Users(?:/{_USER})?|/root)"
#: The home folder as a variable: expanded bare or in double quotes only;
#: also with the ``$`` escaped, as inside ``bash -c "..."`` (``\$HOME``,
#: the usual way to leave it to the inner shell).
_HOME_VAR = r"(?:\\?\$HOME|\\?\$\{HOME\})"
#: The home folder as a tilde (``~``, ``~user``): expanded bare only.
_HOME_TILDE = r"(?:~(?:[A-Za-z_][\w.-]*)?)"
#: Folders in the home folder that hold aipager's protected folders.
_HOME_PARENTS = r"(?:/\.config|/\.local(?:/share|/state)?)"


def _target_body(*homes: str) -> str:
    """One of ``homes`` (or one of the folders in it that hold the
    protected ones), or ``/``; then an optional ``/``, ``/.`` or ``/*``."""
    return rf"(?:(?:{'|'.join(homes)}){_HOME_PARENTS}?|/)/?[.*]?"


#: A whole-home (or ``/``) folder word: bare, or quoted as a whole the way
#: the shell would still expand it (a quote opened here must close right
#: after it, so ``'/ x'`` is not a folder, and ``'~'`` or ``'$HOME'`` is
#: plain text), then an optional unquoted ``/.config``-style folder and
#: ``/``, ``/.`` or ``/*`` (``"$HOME"/.config``), ending where the shell
#: word ends (or the string around a ``bash -c "…"``, or an escaped quote
#: that closes one inside another: ``bash -c "bash -c \"grep -r x ~\""``).
_TARGET = (
    r"(?:"
    rf"{_target_body(_HOME_TILDE, _HOME_VAR, _HOME_PATH)}"
    rf'|\\?"{_target_body(_HOME_VAR, _HOME_PATH)}\\?"'
    rf"|'{_target_body(_HOME_PATH)}'"
    rf"){_HOME_PARENTS}?/?[.*]?"
    r"""(?=[\s;&|()<>`"']|\\["'\n]|$)""")

#: The text to find is given by an option (``-e x``, ``-f file``,
#: ``--regexp``, ``--file``), so every other word may be a folder.
_TEXT_BY_OPTION = (rf"(?={_SEG}*?{_SP}"
                   r"(?:-[A-Za-z0-9]*[ef]|--regexp\b|--file\b))")
#: After a search tool's name: a folder word anywhere after the text to
#: find (the first word that is not an option, unless an option gave it),
#: never the word right after ``-e``/``-f``/``--regexp``/``--file``.
_FOLDER_AFTER_TEXT = (
    rf"(?:{_TEXT_BY_OPTION}{_SEG}*?|{_OPTS}{_SP}+{_WORD}{_SEG}*?)"
    rf"(?<!-e)(?<!-f)(?<!--regexp)(?<!--file){_SP}{_TARGET}")
#: After a listing tool's name: a folder word anywhere.
_FOLDER_ANYWHERE = rf"{_SEG}*?{_SP}{_TARGET}"

#: rgrep, rg, ag, ack, fd: always recursive, the first word is the text.
SEARCH_TEXT_FIRST = (rf"{_command('rgrep|rg|ag|ack|ack-grep|fd|fdfind')}"
                     rf"{_FOLDER_AFTER_TEXT}")
#: grep / egrep / fgrep with a recursive option anywhere in the command.
SEARCH_GREP_RECURSIVE = (
    rf"{_command('[ef]?grep')}"
    rf"(?={_SEG}*?{_SP}(?:-[A-Za-z0-9]*[rR]|--recursive|--dereference-recursive"
    rf"|-d{_SP}*recurse|--directories(?:=|{_SP}+)recurse))"
    rf"{_FOLDER_AFTER_TEXT}")
#: find: a folder among the start points (before the first ``-``, ``(``
#: or ``!`` word), after find's own ``-H``/``-L``/``-P``/``-D x``/``-O1``.
SEARCH_FIND = (rf"{_command('find')}(?:{_SP}+-[HLP])*"
               rf"(?:{_SP}+-D{_SP}+{_UNIT}+)?(?:{_SP}+-O\d*)?"
               rf"(?:{_SP}+(?![-(!\\]){_WORD})*?{_SP}+{_TARGET}")
#: tree and du: every word that is not an option is a folder.
LIST_TREE_DU = rf"{_command('tree|du')}{_FOLDER_ANYWHERE}"
#: ls -R / ls --recursive (capital R: ``ls -r`` only reverses the order).
LIST_LS_RECURSIVE = (rf"{_command('ls')}"
                     rf"(?={_SEG}*?{_SP}(?:-[A-Za-z0-9]*R|--recursive))"
                     rf"{_FOLDER_ANYWHERE}")
#: rg --files and ack -f: list every file, every word is a folder (rg's
#: own ``-f`` reads a file of texts to find instead).
LIST_FILES = (
    rf"(?:{_command('rg')}(?={_SEG}*?{_SP}--files(?![\w-]))"
    rf"|{_command('ack|ack-grep')}(?={_SEG}*?{_SP}-f(?![\w-])))"
    rf"{_FOLDER_ANYWHERE}")

DENY_BASH_SEARCH_PATTERNS: tuple[str, ...] = (
    SEARCH_TEXT_FIRST,
    SEARCH_GREP_RECURSIVE,
    SEARCH_FIND,
    LIST_TREE_DU,
    LIST_LS_RECURSIVE,
    LIST_FILES,
)

# ----- the search rules, read in linear time ------------------------------
#
# The patterns above start a command after every ``;&|(`` and backtick,
# inside quotes or not, escaped or not (a re-parse through ``eval``,
# ``bash -c "..."``, backticks or ``$'...'`` turns ``\;`` into a real
# ``;``), and from each start they read a quoted string as one unit and
# an escaped character as part of a word. So one start's reading may run
# past many later starts: in ``\`a=``, ``\""\;rg x `` or ``\"";rg x ``
# repeated, each string closes where the next one opens, every start
# reads to the end of the command, and 100 KB took from half a minute
# (an escaped quote before a quote pair) to a minute (``\`a=``).
# :func:`_search_hit` gives the same verdict (never a more permissive
# one) in linear time, from a copy in which each escaped separator is
# ``\`` and :data:`_ESCAPED_MARK` (:func:`_escaped_starts_plain`):
#
# 1. the pattern from every start, reading only units that hold no start
#    (a string or an escape that holds a separator is where a reading
#    would run past the next start);
# 2. the pattern from every start up to the first unit that holds a
#    start, after the name or before it (in a setting or a wrapper's
#    option).
#
# Each start reads only up to the next start: linear. Where a reading of
# 1 or 2 meets a unit that holds a start (2 always does, 1 only in a
# lookahead for ``-r``, ``-R``, ``--files``, ``-f`` or ``-e``), main's
# reading goes on right after that unit (after the string's closing
# quote, or after the ``\;``) up to where that command ends
# (:func:`_stream`), and the match counts when what main still needs
# stands at a unit of that stretch: the option the lookahead looked for,
# and for 2 a home or ``/`` folder word (read past before the name, the
# name first). Each stretch is walked once (its answer is kept for every
# place it was read from), so this stays linear too. Where a word of
# main's starts in that stretch is taken loosely, so a command may be
# refused that main allows, never the reverse.
#
# One difference of the copy is visible to the patterns: a user name in
# ``/home/<user>`` stops at ``;`` but takes the mark, so a folder word
# there may also end at the mark.

#: Stands for the separator of an escaped ``\;``, ``\&``, ``\|``, ``\(``
#: or ``\``` in the copy the search rules read (a private-use character).
_ESCAPED_MARK = "\uf8fe"
#: A backslash and the character it escapes, read left to right (so
#: ``\\\\;`` is an escaped backslash, then a real ``;``).
_ESCAPED_RE = re.compile(r"\\(.)", re.S)
#: Each separator a search rule starts a command after, as the mark.
_ESCAPED_START = {c: _ESCAPED_MARK for c in ";&|(`"}


def _escaped_starts_plain(text: str) -> str:
    """*text* with each escaped separator, ``(`` or backtick written as
    ``\\`` and :data:`_ESCAPED_MARK` (see the notes above)."""
    if "\\" not in text:
        return text
    return _ESCAPED_RE.sub(
        lambda m: "\\" + _ESCAPED_START.get(m[1], m[1]), text)


#: The characters main's patterns start a command after (a newline that
#: does not continue a line aside), in the copy.
_STARTS = ";&|(`" + _ESCAPED_MARK
#: Where main's patterns start a command, in the copy: the start, after
#: a separator or an escaped one, or after a newline that does not
#: continue a line. A lookbehind, so a match never takes in the next
#: start.
_ANY_START = (r"(?:^|(?<=[;&|(`])|(?<=\\" + _ESCAPED_MARK
              + r")|(?<!\\\n)(?<=\n))")
#: A unit that holds a start: an escaped separator, or a quoted string up
#: to the first start in it (taken in, so the match ends right after it).
#: Its three groups tell the kinds apart (:func:`_going_on`); nothing
#: else in the searches has a group.
_CROSS = (r"(?:(\\" + _ESCAPED_MARK
          + r")|('[^'\n" + _STARTS + r"]*[" + _STARTS + r"])"
          + r'|("[^"\n' + _STARTS + r"]*[" + _STARTS + r"]))")
#: A folder word that may also end at the mark (see the notes above).
_MARK_TARGET = _TARGET.replace(r"""(?=[\s;&|()<>`"']""",
                               r"""(?=[\s;&|()<>`"'""" + _ESCAPED_MARK + "]")
#: A word unit and a command unit that hold no start (quoted strings and
#: escapes included).
_STOP_UNIT = (r"""(?:[^\s;&|()<>`"'\\]|\\[^\n""" + _ESCAPED_MARK
              + r"""]|'[^'\n""" + _STARTS + r"""]*'|"[^"\n""" + _STARTS
              + r"""]*")""")
_STOP_SEG = rf"(?:{_STOP_UNIT}|{_SP}|[<>])"
_STOP_WRAP_ARG = rf"(?:-{_STOP_UNIT}*|\d{_STOP_UNIT}*)"

#: The options a search rule's lookaheads look for after the name.
_OPT_RECURSIVE = (rf"{_SP}(?:-[A-Za-z0-9]*[rR]|--recursive"
                  rf"|--dereference-recursive|-d{_SP}*recurse"
                  rf"|--directories(?:=|{_SP}+)recurse)")
_OPT_LS_RECURSIVE = rf"{_SP}(?:-[A-Za-z0-9]*R|--recursive)"
_OPT_FILES = _SP + r"--files(?![\w-])"
_OPT_ACK_FILES = _SP + r"-f(?![\w-])"
_OPT_TEXT = rf"{_SP}(?:-[A-Za-z0-9]*[ef]|--regexp\b|--file\b)"
#: What main's reading may still need after a unit that holds a start:
#: a home or ``/`` folder word, or one of those options. Each starts with
#: a blank, so only a blank that is a unit of its own can start one.
_FEATURES: tuple[str, ...] = (rf"(?={_SP}{_MARK_TARGET})", _OPT_RECURSIVE,
                              _OPT_LS_RECURSIVE, _OPT_FILES, _OPT_ACK_FILES,
                              _OPT_TEXT)
_FEATURE_RES = tuple(re.compile(f) for f in _FEATURES)
_TARGET_FEATURE = 0
_TEXT_FEATURE = _FEATURES.index(_OPT_TEXT)


#: How each :data:`_CROSS` begins (its first group).
_CROSS_HEAD = _CROSS[:_CROSS.index(_ESCAPED_MARK) + 1]


class _Search:
    """One regex of searches 1 and 2: a shared *head*, then ways of
    reading, tried in order. For each way: its marker group (empty, so a
    match tells which way it took), *seeks*, ``(first group, feature)``
    for each lookahead that may stop at a unit holding a start (three
    groups each, one of which takes part when it does), the first groups
    of every unit holding a start it may meet, and whether a folder word
    must follow that unit (search 2).

    A match counts only when :func:`_leads_on` agrees; the ways are put
    in an order where a way that matched but does not count means no
    later way would count from that start either (each later way needs
    at least what the earlier one needed, the unit being the same one: the
    first that holds a start after the name)."""

    __slots__ = ("rx", "ways", "kinds")

    def __init__(self, head: str, ways: list[tuple[list, bool]]) -> None:
        text, groups, meta = head + "(?:", 0, []
        #: each crossing group's kind: 0 escaped, 1 single-, 2 double-quoted
        self.kinds: dict[int, int] = {}
        for k, (parts, cross) in enumerate(ways):
            text += ("|" if k else "") + "()"
            groups += 1
            marker, seeks, units = groups, [], []
            for part in parts:
                if isinstance(part, tuple):
                    part, feature = part
                    seeks.append((groups + 1, feature))
                count = part.count(_CROSS_HEAD)
                units.extend(groups + 1 + 3 * i for i in range(count))
                self.kinds.update((groups + 1 + i, i % 3)
                                  for i in range(3 * count))
                groups += 3 * count
                text += part
            meta.append((marker, tuple(seeks), tuple(units), cross))
        self.rx = re.compile(text + ")")
        assert self.rx.groups == groups, text
        self.ways: tuple[tuple[int, tuple[tuple[int, int], ...],
                               tuple[int, ...], bool], ...] = tuple(meta)


def _seek(want: str, how: str) -> tuple[str, int] | str:
    """A lookahead for *want* later in the command. *how*: ``"found"``
    reads no unit that holds a start before it (no group); ``"or"`` may
    stop at one instead, ``"stop"`` only there (main's lookahead reads on
    past it: :class:`_Search` checks the rest)."""
    if how == "found":
        return rf"(?={_STOP_SEG}*?{want})"
    feature = _FEATURES.index(want)
    if how == "or":
        return (rf"(?={_STOP_SEG}*?(?:{want}|{_CROSS}))", feature)
    return (rf"(?={_STOP_SEG}*?{_CROSS})", feature)


def _command_items(cross: bool) -> str:
    """:data:`_CMD` from any start (settings, wrappers, ``bash -c "``);
    with *cross*, only the ways of reaching a unit that holds a start in
    a setting or a wrapper's option, before any name."""
    items = (rf"{_ANY_START}{_SP}*(?:{_WRAP}(?:{_SP}+{_STOP_WRAP_ARG})*"
             rf"{_SP}+|{_SHELL_C}|[A-Za-z_]\w*={_STOP_UNIT}*{_SP}+)*")
    if not cross:
        return items + r"(?:[\w.~+-]*/)*"
    return (items + rf"(?:{_WRAP}(?:{_SP}+{_STOP_WRAP_ARG})*{_SP}+[-\d]"
            rf"{_STOP_UNIT}*|[A-Za-z_]\w*={_STOP_UNIT}*){_CROSS}")


_NAME_END = r"(?![\w./-])"
_LAST_FOLDER = rf"(?<!-e)(?<!-f)(?<!--regexp)(?<!--file){_SP}{_MARK_TARGET}"


def _after_text(cross: bool, by_option: str | None) -> list:
    """:data:`_FOLDER_AFTER_TEXT` read with units that hold no start.
    *by_option*: None for its second way (the first word after the
    options is the text, the folder after it), else how the first way's
    lookahead for ``-e``/``-f`` is read (:func:`_seek`). With *cross*, up
    to the first unit holding a start instead of the folder."""
    end = _CROSS if cross else _LAST_FOLDER
    if by_option is not None:
        return [_seek(_OPT_TEXT, by_option), rf"{_STOP_SEG}*?{end}"]
    if not cross:
        return [rf"(?:{_SP}+-{_STOP_UNIT}*)*{_SP}+(?!-){_STOP_UNIT}+"
                rf"{_WORD_END}{_STOP_SEG}*?{end}"]
    return [rf"(?:{_SP}+-{_STOP_UNIT}*)*{_SP}+(?:-{_STOP_UNIT}*{_CROSS}"
            rf"|(?!-)(?:{_STOP_UNIT}*{_CROSS}|{_STOP_UNIT}+{_WORD_END}"
            rf"{_STOP_SEG}*?{_CROSS}))"]


def _find_words(cross: bool) -> str:
    """:data:`SEARCH_FIND`'s words after ``find``; with *cross*, up to
    the first unit that holds a start instead of the folder."""
    word = rf"{_SP}+(?![-(!\\]){_STOP_UNIT}+{_WORD_END}"
    if cross:
        last = (rf"{_SP}+(?![-(!\\]){_STOP_UNIT}*{_CROSS}")
    else:
        last = rf"{_SP}+{_MARK_TARGET}"
    rest = rf"(?:{_SP}+-O\d*)?(?:{word})*?{last}"
    if cross:
        debug = (rf"(?:{_SP}+-D{_SP}+(?:{_STOP_UNIT}*{_CROSS}"
                 rf"|{_STOP_UNIT}+{rest})|{rest})")
    else:
        debug = rf"(?:{_SP}+-D{_SP}+{_STOP_UNIT}+)?{rest}"
    return rf"(?:{_SP}+-[HLP])*{debug}"


def _searches(pat: str) -> tuple[_Search, ...]:
    """Search rule *pat*'s regexes for searches 1 and 2 (see the notes
    above): its ways of reading a command, split where a lookahead may
    stop at a unit holding a start, so a match tells which lookaheads did
    (:class:`_Search`). The text-first rules need two regexes: a way whose
    lookahead for ``-e`` only stops at that unit needs that option after
    it, which reading on to a folder word after the unit does not."""
    head = _command_items(False)

    def anywhere(cross: bool) -> str:
        return rf"{_STOP_SEG}*?" + (_CROSS if cross else
                                     rf"{_SP}{_MARK_TARGET}")

    if pat in (SEARCH_TEXT_FIRST, SEARCH_GREP_RECURSIVE):
        name: list = ([r"(?:rgrep|rg|ag|ack|ack-grep|fd|fdfind)", _NAME_END]
                      if pat == SEARCH_TEXT_FIRST else
                      [r"(?:[ef]?grep)", _NAME_END,
                       _seek(_OPT_RECURSIVE, "or")])
        return (
            _Search(head, [(name + _after_text(False, None), False),
                           (name + _after_text(False, "found"), False),
                           (name + _after_text(True, None), True),
                           (name + _after_text(True, "found"), True)]),
            _Search(head, [(name + _after_text(False, "stop"), False),
                           (name + _after_text(True, "stop"), True)]),
        )
    if pat == SEARCH_FIND:
        return (_Search(head, [(["find", _NAME_END, _find_words(c)], c)
                               for c in (False, True)]),)
    if pat == LIST_TREE_DU:
        return (_Search(head, [(["(?:tree|du)", _NAME_END, anywhere(c)], c)
                               for c in (False, True)]),)
    if pat == LIST_LS_RECURSIVE:
        return (_Search(head, [(["ls", _NAME_END,
                                 _seek(_OPT_LS_RECURSIVE, "or"), anywhere(c)],
                                c) for c in (False, True)]),)
    assert pat == LIST_FILES
    return (_Search(head, [
        (["rg", _NAME_END, _seek(_OPT_FILES, "or"), anywhere(c)], c)
        if tool == "rg" else
        (["(?:ack|ack-grep)", _NAME_END, _seek(_OPT_ACK_FILES, "or"),
          anywhere(c)], c)
        for c in (False, True) for tool in ("rg", "ack")]),)


#: Each search rule's command names.
_SEARCH_NAMES = {
    SEARCH_TEXT_FIRST: r"(?:rgrep|rg|ag|ack|ack-grep|fd|fdfind)",
    SEARCH_GREP_RECURSIVE: r"(?:[ef]?grep)",
    SEARCH_FIND: r"(?:find)",
    LIST_TREE_DU: r"(?:tree|du)",
    LIST_LS_RECURSIVE: r"(?:ls)",
    LIST_FILES: r"(?:rg|ack|ack-grep)",
}
#: The option each rule needs after its name, among :data:`_FEATURES`
#: (None for none; ``rg --files`` and ``ack -f`` take either).
_NEEDS = {
    SEARCH_TEXT_FIRST: (), SEARCH_GREP_RECURSIVE: (1,), SEARCH_FIND: (),
    LIST_TREE_DU: (), LIST_LS_RECURSIVE: (2,), LIST_FILES: (3, 4),
}
#: Each search rule's searches (:func:`_searches`) and its names alone.
_SEARCH_VARIANTS: dict[str, tuple[tuple[_Search, ...], re.Pattern]] = {
    pat: (_searches(pat), re.compile(_SEARCH_NAMES[pat] + _NAME_END))
    for pat in DENY_BASH_SEARCH_PATTERNS
}
#: Search 2 before the name, in a setting or a wrapper's option (the same
#: for every rule).
_BEFORE_NAME = _Search("", [([_command_items(True)], True)])
#: Is there a unit that could hold a start at all (a quote, or an escaped
#: separator)? Without one, no reading meets one.
_MAY_CROSS_RE = re.compile(r"""['"]|\\""" + _ESCAPED_MARK)
#: One step of main's reading of a command: a run of plain characters,
#: an escaped character (a backslash-newline is a blank), a quoted string,
#: or a run of blanks and redirections (each blank its own unit: only the
#: last of a run can start a folder word or an option).
_STEP_RE = re.compile(r"""[^\s;&|()<>`"'\\]+|\\[\s\S]|'[^'\n]*'|"[^"\n]*"|[\x20\t<>]+""")
#: The same steps run together (main's reading of one command in one
#: call), for a quick look at a short stretch (:func:`_absent`).
_STEPS_RE = re.compile("(?:" + _STEP_RE.pattern + ")*")
#: How far that quick look reads; a longer stretch is walked
#: (:func:`_stream`), each place once.
_QUICK = 512


def _first_from(found: list[int], at: int) -> int:
    """The index of the first of the sorted *found* at or after *at* (the
    hook's import closure stays as it is: no ``bisect`` here)."""
    lo, hi = 0, len(found)
    while lo < hi:
        mid = (lo + hi) // 2
        if found[mid] < at:
            lo = mid + 1
        else:
            hi = mid
    return lo


def _absent(plain: str, at: int, features: list[int], memo: dict) -> bool:
    """True when some of *features* surely does not start in main's
    reading from *at*: the reading stops within :data:`_QUICK` characters
    at a character no unit starts with, and that feature starts nowhere
    in between, unit or not. False means: walk it (:func:`_stream`)."""
    stop = min(len(plain), at + _QUICK)
    end = _STEPS_RE.match(plain, at, stop).end()
    if end == stop and stop < len(plain):
        return False
    if end < len(plain) and plain[end] in "\"'\\":
        # a quote or backslash the cut may have split: walk it
        return False
    places = memo.get("sorted")
    if places is None:
        places = memo["sorted"] = [
            [m.start() for m in rx.finditer(plain)] for rx in _FEATURE_RES]
    for f in features:
        found = places[f]
        k = _first_from(found, at)
        if k == len(found) or found[k] >= end:
            return True
    return False


class _Walk:
    """One walk of main's reading (:func:`_stream`): where it stops, the
    last place each of :data:`_FEATURES` starts at one of its own units,
    and the same from the walk it ran into (each -1 for none)."""

    __slots__ = ("end", "own", "tail")

    def __init__(self, end: int, own: list[int], tail: tuple[int, ...]):
        self.end, self.own, self.tail = end, own, tail

    def last(self, at: int) -> tuple[int, ...]:
        """For each feature, its last place in the reading from *at* (a
        place this walk passed): the walk it ran into comes later."""
        return tuple(t if t >= 0 else (o if o >= at else -1)
                     for o, t in zip(self.own, self.tail))

    def has(self, feature: int, at: int) -> bool:
        """Whether *feature* starts in the reading from *at*."""
        return self.tail[feature] >= 0 or self.own[feature] >= at


def _stream(plain: str, at: int, memo: dict) -> tuple[int, tuple[int, ...]]:
    """Main's reading of one command going on from *at* (a unit's end):
    where it stops (a separator, a newline, a ``)``, a quote that never
    closes on its line, or the end), and for each of :data:`_FEATURES`
    the last place it starts at a unit of that reading (-1 for none).
    *memo* keeps, for every place a walk passed, that walk: a reading that
    meets an earlier one stops there and takes the rest from it, so each
    place is walked once."""
    walks = memo.setdefault("walks", {})
    known = walks.get(at)
    if known is not None:
        return known.end, known.last(at)
    found = memo.get("features")
    if found is None:
        found = memo["features"] = [
            {m.start() for m in rx.finditer(plain)} for rx in _FEATURE_RES]
    start, own = at, [-1] * len(_FEATURES)
    path = []
    tail: _Walk | None = None
    n = len(plain)
    while at < n:
        tail = walks.get(at)
        if tail is not None:
            break
        path.append(at)
        step = _STEP_RE.match(plain, at)
        if step is None:
            break
        first, at = plain[step.start()], step.end()
        if first == "\\":
            # a backslash-newline is a blank of its own, ``\ `` is not
            blank = at - 2 if plain[at - 1] == "\n" else -1
        else:
            blank = at - 1 if plain[at - 1] in "\x20\t" else -1
        if blank >= 0:
            for f, places in enumerate(found):
                if blank in places:
                    own[f] = blank
    if tail is not None:
        walk = _Walk(tail.end, own, tail.last(at))
    else:
        walk = _Walk(at, own, (-1,) * len(_FEATURES))
    walks.update(dict.fromkeys(path, walk))
    walks[start] = walk
    return walk.end, walk.last(start)


def _going_on(m: re.Match, units: tuple[int, ...],
              kinds: dict[int, int]) -> int | None:
    """Where main's reading goes on after the unit holding a start that
    match *m* met (every such unit one match meets is the same one, the
    first after the name; *units*: the first groups of the way's units,
    *kinds*: each group's kind): right after the ``\\;``, or after the
    closing quote of the string (None when it never closes on its line,
    so main's reading stops there too). The last group the match closed
    is such a unit's when it met one (the unit ends it, or a lookahead
    stopped there); the units are searched only when it is not."""
    g = m.lastindex
    kind = kinds.get(g) if g is not None and m.start(g) >= 0 else None
    if kind is None:
        for first in units:
            for k in range(3):
                if m.start(first + k) >= 0:
                    g, kind = first + k, k
                    break
            if kind is not None:
                break
        else:
            return None
    end = m.end(g)
    if kind == 0:
        return end
    plain = m.string
    close = plain.find("'" if kind == 1 else '"', end)
    if close < 0 or plain.find("\n", end, close) >= 0:
        return None
    return close + 1


def _stopped(m: re.Match, g: int) -> bool:
    """Whether the lookahead whose groups start at *g* stopped at a unit
    holding a start (one of its three groups took part in match *m*)."""
    return m.start(g) >= 0 or m.start(g + 1) >= 0 or m.start(g + 2) >= 0


def _leads_on(search: _Search, m: re.Match, memo: dict) -> bool:
    """Whether match *m* of *search* counts: what main's reading still
    needs after the unit holding a start (if it met one) stands there."""
    for marker, seeks, units, cross in search.ways:
        if m.start(marker) >= 0:
            break
    waiting = [feature for g, feature in seeks if _stopped(m, g)]
    if not cross and not waiting:
        return True
    on = _going_on(m, units, search.kinds)
    if on is None:
        return False
    walk = memo.get("walks", {}).get(on)
    if walk is None:
        need = [_TARGET_FEATURE, *waiting] if cross else waiting
        if _absent(m.string, on, need, memo):
            return False
        _stream(m.string, on, memo)
        walk = memo["walks"][on]
    if cross and not walk.has(_TARGET_FEATURE, on):
        return False
    return all(walk.has(feature, on) for feature in waiting)


#: A newline no backslash stands before: every reading of main's stops
#: there (a string or a unit never holds one, a blank only after ``\\``).
_HARD_STOP_RE = re.compile(r"(?<!\\)\n")


def _lines(plain: str, memo: dict) -> list[tuple[int, int]]:
    """The stretches between two :data:`_HARD_STOP_RE` newlines that hold
    a folder word's text: no match of the searches can be anywhere else
    (each match, and each reading after its unit, holds a folder word and
    never passes such a newline). Kept in *memo*."""
    lines = memo.get("lines")
    if lines is None:
        stops = [m.start() for m in _HARD_STOP_RE.finditer(plain)]
        stops.append(len(plain))
        lines = []
        for t in _FEATURE_RES[_TARGET_FEATURE].finditer(plain):
            k = _first_from(stops, t.start())
            line = (stops[k - 1] + 1 if k else 0, stops[k])
            if not lines or lines[-1] != line:
                lines.append(line)
        memo["lines"] = lines
    return lines


def _search_hit(pat: str, normalized: str, memo: dict) -> bool:
    """Whether search rule *pat* matches *normalized* as main's pattern
    would (or might: see the notes above), in linear time. *memo* keeps
    the copy, the readings walked and the places found across the
    rules."""
    if "plain" not in memo:
        plain = memo["plain"] = _escaped_starts_plain(normalized)
        memo["walked"] = {}
        # every match ends at a folder word or needs one after it
        memo["any"] = _FEATURE_RES[_TARGET_FEATURE].search(plain) is not None
        memo["cross"] = memo["any"] and (
            _MAY_CROSS_RE.search(plain) is not None)
    if not memo["any"]:
        return False
    plain, walked = memo["plain"], memo["walked"]
    has = memo.setdefault("has", {})

    def anywhere(feature: int) -> bool:
        # the feature's text anywhere (a match needs it where it counts)
        if feature not in has:
            has[feature] = _FEATURE_RES[feature].search(plain) is not None
        return has[feature]

    needs = _NEEDS[pat]
    if needs and not any(anywhere(f) for f in needs):
        return False
    searches, names = _SEARCH_VARIANTS[pat]
    for k, search in enumerate(searches):
        # the second regex's ways all need ``-e``/``-f`` after the unit
        if k and not (memo["cross"] and anywhere(_TEXT_FEATURE)):
            break
        for begin, end in _lines(plain, memo):
            for m in search.rx.finditer(plain, begin, end):
                if _leads_on(search, m, walked):
                    return True
    if not memo["cross"]:
        return False
    # search 2 before the name: the name, then the folder word (and the
    # option the rule needs) after it
    if "before" not in memo:
        memo["before"] = [
            on for begin, end in _lines(plain, memo)
            for m in _BEFORE_NAME.rx.finditer(plain, begin, end)
            if (on := _going_on(m, _BEFORE_NAME.ways[0][2],
                                _BEFORE_NAME.kinds)) is not None]
    for on in memo["before"]:
        stop, last = _stream(plain, on, walked)
        if last[_TARGET_FEATURE] < 0:
            continue
        name = names.search(plain, on, stop)
        if name is None or last[_TARGET_FEATURE] <= name.start():
            continue
        if not needs or any(last[f] > name.start() for f in needs):
            return True
    return False


# ---------------------------------------------------------------------------
# Bash command patterns denied from Telegram (case-sensitive regex).
# Covers daemon manipulation, escalation, pipe-to-shell, and — critically —
# nested ``claude`` invocations + privilege flags that would let an
# in-session user craft a privileged claude instance.
#
# Best effort, not a wall: a role with Bash can still reach around any
# pattern (a name held in a variable, a script written with a file tool
# and then run, eval, a process signalled by number). The real boundary
# for restricted roles is having no shell at all (RESTRICTED_DENY_TOOLS).
# ---------------------------------------------------------------------------

#: A bracket or brace group in a glob word. Its inside holds no
#: separator, quote, ``=``, ``:`` or ``.``, so a run of brackets is read
#: once instead of once per bracket (patterns that may start after
#: ``.``, ``=`` or ``:`` use it).
_GLOB_GROUP = (r"\[[^\][/\s;&|()<>`'\"=:.]*\]"
               r"|\{[^{}/\s;&|()<>`'\"=:.]*\}")


#: A brace group in one path folder: anything but ``/``, a blank or the
#: closing brace (``{aipager,a.b}``). Only for a pattern that starts at a
#: fixed folder name, so a group never holds another start. Brackets are
#: left to :data:`BASH_GLOB_REACHES_AIPAGER_DIR`, which matches them as
#: bash does (``[[:lower:]]ip`` has three letters and is not aipager).
_FOLDER_GLOB_GROUP = r"\{[^}/\s]*\}"


def _glob_word(letters: str, group: str = _GLOB_GROUP) -> str:
    """A word of *letters*, wildcards and bracket or brace groups with at
    least one wildcard or group. No lookahead: each piece consumes only
    what it may hold, so a long word is read in linear time."""
    return (rf"[{letters}]*(?:[*?]|{group})"
            rf"(?:[{letters}*?]|{group})*")


#: A glob or brace word that could match ``aipager`` (any case): only
#: letters of "aipager", wildcards and bracket or brace groups, with at
#: least one wildcard, bracket or brace (``aipage?``, ``aip*r``, ``a*``,
#: ``*``, ``[a]ipager``, ``{aipager,x}``). ``*.conf`` and ``nvim*`` do
#: not match.
_AIPAGER_GLOB = rf"(?i:{_glob_word('aipger')})"
#: The same as one path folder, where a brace group may hold any
#: character but ``/`` and a blank (:data:`_FOLDER_GLOB_GROUP`).
_AIPAGER_FOLDER_GLOB = rf"(?i:{_glob_word('aipger', _FOLDER_GLOB_GROUP)})"
#: The subcommands that change who controls the machine or stop the
#: daemon: any ``aipager setup`` form (it grants roles), ``config``,
#: ``uninstall``, ``service``, ``start``.
_AIPAGER_SUBCOMMAND = r"(?:service|config|start|setup|uninstall)\b"
#: Options before the subcommand (``-v``, ``--verbose``, ``--x=1``). An
#: option stops before another ``aipager`` inside it, which starts a
#: match of its own: so ``aipager -aipager -aipager ...`` is read once.
_OPTIONS = r"(?:\s+-(?:(?!(?i:aipager))[^\s;&|()<>`])*)*"
#: The same options on one line (a blank, never a newline, before each),
#: for a pattern that may start on every line.
_LINE_OPTIONS = r"(?:[\x20\t]+-(?:(?!(?i:aipager))[^\s;&|()<>`])*)*"
#: aipager's own commands named above: the program in any case (a macOS
#: disk runs ``AIPAGER``), options between it and the subcommand; also
#: through ``python -m aipager[.cli][.__main__]`` (``-m`` glued to the
#: name or after other flags too: ``-maipager``, ``-Imaipager``) and a
#: path to the binary.
BASH_AIPAGER_CLI = (r"(?:\b|(?<=-)[A-Za-z]*m)(?i:aipager)"
                    rf"(?:\.cli)?(?:\.__main__)?{_OPTIONS}"
                    rf"\s+{_AIPAGER_SUBCOMMAND}")
#: One shell word's characters: never a blank or a separator, so a run
#: of them stays inside one command.
_TOKEN = r"[^\s;&|()<>`]"
#: A function's body may be any compound command: ``{``, ``(``,
#: ``((``, ``[[``, ``if``, ``while``, ``until``, ``for``, ``select`` or
#: ``case`` next (``f() while aip*r setup; do break; done``).
_COMPOUND_AHEAD = (r"(?=[\x20\t]*(?:[{(]|\[\[|if|while|until|for|select"
                   r"|case))")
#: Where a word is run as a program: the start of a command (the start,
#: after ``;``, ``&``, ``|``, ``(``, a backtick, ``$(``, a newline, or
#: the ``()`` of a function's ``name()`` before its body), then any run
#: of: a function's ``function NAME`` before its body, ``env``,
#: ``nohup``, ``exec``, ``command``, ``time``, ``nice``, ``timeout``,
#: ``sudo``, ``doas``, ``builtin``, the keywords ``if``, ``then``,
#: ``do``, ``else``, ``elif``, ``while``, ``until``, ``!`` and ``{``
#: (with their options); and an optional path. So ``{ function f {``,
#: ``if function f {``, ``then function f {`` and ``time function f {``
#: are program positions after the last ``{`` too.
#:
#: The name after ``function`` is one whole word, as bash reads it
#: (``function f{ ...`` names ``f{``): read whole, it is never split, so
#: a long name word (``function ifif...``, ``function f{f{...``) is read
#: once instead of once per place a compound word could start in it.
#:
#: Cost: a match starts only at a separator, and every piece after it
#: (``function NAME``, blanks, wrapper words, options) takes text of its
#: own and stays on that one command, so the commands are read once
#: each: linear on any input.
_PROGRAM_POSITION = (
    rf"(?:^|[;&|(`\n]|\([\x20\t]*\){_COMPOUND_AHEAD})[\x20\t]*"
    r"(?:(?:env|nohup|exec|command|time|nice|timeout|sudo|doas|builtin"
    r"|if|then|do|else|elif|while|until|!|\{)"
    rf"(?:[\x20\t]+-{_TOKEN}+|[\x20\t]+\w+={_TOKEN}*|[\x20\t]+\d+[smhd]?)*"
    r"[\x20\t]+"
    rf"|function[\x20\t]+{_TOKEN}+(?!{_TOKEN})[\x20\t]*{_COMPOUND_AHEAD})*"
    rf"(?:{_TOKEN}*/)?")
#: A glob in the program name that could match aipager, run with one of
#: those subcommands (``aip*r setup``, ``/usr/local/bin/aip* config``).
BASH_AIPAGER_GLOB_PROGRAM = (rf"{_PROGRAM_POSITION}{_AIPAGER_GLOB}"
                             rf"{_LINE_OPTIONS}[\x20\t]+{_AIPAGER_SUBCOMMAND}")
#: ``xargs`` (run as a program) running aipager (or a glob that could
#: match it) with whatever arguments arrive on its input. ``xargs grep
#: aipager`` (a search) is not this: there the program is ``grep``. An
#: ``xargs`` that is an option's value (``xargs -n xargs``) starts no
#: match of its own.
BASH_XARGS_AIPAGER = (
    rf"{_PROGRAM_POSITION}xargs"
    rf"(?:[\x20\t]+-[IndPLsEa][\x20\t]+[^\s;&|()<>`-]{_TOKEN}*"
    rf"|[\x20\t]+-{_TOKEN}+)*[\x20\t]+"
    rf"(?:{_TOKEN}*/)?(?:(?i:aipager)|{_AIPAGER_GLOB})"
    r"(?=$|[\s;&|)])")
#: ``(?=(X))\1`` matches X once and never tries it again (an atomic
#: group, which Python 3.10's ``re`` lacks): a pattern that has to find
#: a command word and then a name later on the line looks for the word
#: once per line, so a line of thousands of command words is still read
#: in linear time.
BASH_SYSTEMCTL_AIPAGER = r"(?:^|\n)(?=(.*?\bsystemctl\b))\1.*\baipager\b"
BASH_RM_AIPAGER = (r"(?:^|\n)(?=(.*?\brm\b))\1"
                   r".*(\.config/aipager|\.claude|\.local/share/aipager)")
#: Killing the daemon by name.
BASH_KILL_AIPAGER = (r"(?:^|\n)(?=(.*?\b(?:p?kill|killall)\b))\1"
                     r".*\baipager\b")
#: The macOS service by name (``com.aipager.daemon``).
BASH_LAUNCHCTL_AIPAGER = r"(?:^|\n)(?=(.*?\blaunchctl\b))\1.*\baipager\b"
#: A Python interpreter (python, python3, python3.12, ipython, pypy; also
#: under ``uv run`` / ``uvx`` or a path) running code that imports
#: aipager's own modules (its config writer), from ``-c`` or a here-
#: document: ``from aipager``, ``import aipager``, ``import os,
#: aipager.scope as s``, ``__import__``/``import_module``, and
#: ``runpy.run_module``/``run_path`` of aipager's files. Only after an
#: interpreter word, so a search for the same text (``grep -rn "from
#: aipager import" .``) stays allowed.
BASH_PYTHON_IMPORTS_AIPAGER = (
    r"\A(?=([\s\S]*?(?:^|[\s;&|(/])(?:i?python|pypy)[\d.]*(?![\w-])))\1"
    r"[\s\S]*"
    r"(?:\bfrom\s+aipager\b"
    r"|\bimport\s+(?:[\w.]+(?:\s+as\s+\w+)?\s*,\s*)*aipager\b"
    r"|\b(?:import_module|__import__|run_module)\s*\(\s*[\"']?aipager\b"
    r"|\brun_path\s*\(\s*[\"']?[^()\s\"']*\baipager\b)")
#: Home-folder spellings in a path.
_HOME = r"(?:~|\$HOME|\$\{HOME\}|/home/[^/\s\"']+|/Users/[^/\s\"']+|/root)"
#: The home folder's ``.config``, ``.local``, ``.local/share`` or
#: ``.local/state`` itself (not a folder inside it).
_HIDDEN_PARENT = r"\.(?:config|local(?:/share|/state)?)"
#: A glob or brace in the first folder under ``.config/``,
#: ``.local/share/`` or ``.local/state/`` that could match ``aipager``
#: (:data:`_AIPAGER_GLOB`).
BASH_GLOB_AIPAGER_DIR = (
    r"\.(?:config|local/share|local/state)/"
    rf"{_AIPAGER_FOLDER_GLOB}"
    r"(?=$|[/\s\"';&|)])")
#: A glob in the hidden folder itself or in ``.local``'s second folder,
#: then ``aipager`` or a glob that could match it: ``~/.c*/aipager``,
#: ``~/.co?fig/aipager``, ``~/.*/aipager``, ``~/.local/*/aipager``.
_DOT_GLOB = _glob_word("configla")
_MID_GLOB = _glob_word("sharet")
BASH_GLOB_HIDDEN_PARENT = (
    r"(?:^|[\s/\"'=:(<>])\."
    rf"(?:{_DOT_GLOB}/(?:(?:share|state|{_MID_GLOB})/)?|local/{_MID_GLOB}/)"
    rf"(?:(?i:aipager)|{_AIPAGER_GLOB})(?=$|[/\s\"';&|)])")
#: Changing into the home folder's ``.config``, ``.local``,
#: ``.local/share`` or ``.local/state`` itself (then ``aipager/...`` is a
#: relative path no other pattern sees), options allowed (``cd -P``,
#: ``cd --``, ``pushd -n``). ``cd`` inside an option word (``-cd``) is
#: not a start: an option run never holds another start, so a run of
#: ``cd -cd -cd ...`` is read once.
BASH_CD_CONFIG_PARENT = (
    r"(?<![\w-])(?:cd|pushd)(?:\s+-[A-Za-z-]*)*\s+[\"']?"
    rf"{_HOME}"
    rf"[\"']?/{_HIDDEN_PARENT}/?[\"']?(?=$|[\s;&|)])")
#: The same in two steps: into the home folder (``cd``, ``cd ~``, ``cd
#: $HOME``), then into ``.config`` or ``.local`` by its relative name.
BASH_CD_HOME_THEN_PARENT = (
    rf"(?<![\w-])(?:cd|pushd)(?:[\x20\t]+-[A-Za-z-]*)*(?:[\x20\t]+{_HOME}/?)?[\x20\t]*"
    rf"(?:&&|;|\n|\|\|)\s*"
    rf"(?:cd|pushd)(?:\s+-[A-Za-z-]*)*\s+{_HIDDEN_PARENT}/?(?=$|[\s;&|)])")
#: A command that copies, archives, links or moves the whole home
#: ``.config`` or ``.local`` folder (or into it): ``cp -r ~/.config x``,
#: ``rsync -a ~/.config/ x``, ``tar cf - ~/.config``, ``ln -s ~/.config
#: x``. A folder inside it (``cp -r ~/.config/nvim x``) is not this.
BASH_COPY_CONFIG_PARENT = (
    rf"{_PROGRAM_POSITION}(?:cp|rsync|tar|bsdtar|zip|7z|ln|mv|scp|rclone)"
    r"(?=\s)[^;&|\n(`)]*?"
    rf"(?:^|[\s=])[\"']?{_HOME}[\"']?/{_HIDDEN_PARENT}(?:/\.?)?[\"']?"
    r"(?=$|[\s;&|)])")
BASH_CONFIG_DIR = r"(?i:\.config/aipager)\b"
BASH_SHARE_DIR = r"(?i:\.local/share/aipager)\b"
BASH_STATE_DIR = r"(?i:\.local/state/aipager)\b"
#: Not read as a regex: the place in a pattern list where
#: :func:`bash_violation` runs :func:`aipager.shell_glob.command_reaches`,
#: which expands each word's braces and matches its globs the way bash
#: does, and refuses a word that could reach aipager's folders or that it
#: cannot read (``~/.config/[[:a]ipager``, ``nvim/{..,x}/aipager``,
#: ``~/.config/[a,]{ipager/x,y}``, ``~/.config/@(aipager)``). As a regex
#: it never matches, so a reader that only knows regexes skips it.
BASH_GLOB_REACHES_AIPAGER_DIR = (
    r"(?!)(?#aipager-shell-glob)")

DENY_BASH_PATTERNS: tuple[str, ...] = (
    r"^(sudo|su)\b",
    BASH_AIPAGER_CLI,
    BASH_AIPAGER_GLOB_PROGRAM,
    BASH_XARGS_AIPAGER,
    BASH_SYSTEMCTL_AIPAGER,
    BASH_RM_AIPAGER,
    BASH_KILL_AIPAGER,
    BASH_LAUNCHCTL_AIPAGER,
    BASH_PYTHON_IMPORTS_AIPAGER,
    BASH_GLOB_AIPAGER_DIR,
    BASH_GLOB_HIDDEN_PARENT,
    BASH_CD_CONFIG_PARENT,
    BASH_CD_HOME_THEN_PARENT,
    BASH_COPY_CONFIG_PARENT,
    # Any command referencing aipager's own dirs — a Telegram session has
    # no legitimate reason to read OR write them. path_violation only
    # guards the Read/Glob/Edit tools, so without these a `cat`/`grep`/`cp`
    # of these paths via Bash would exfiltrate the bot token / scopes.
    # (~/.claude/** is covered by the \bclaude\b pattern below — keep that
    # in mind before ever narrowing it. The one thing it does NOT see is a
    # session's own scratchpad root and the project folder name right after
    # it, which bash_violation normalises away first — see
    # normalize_scratchpad.)
    BASH_CONFIG_DIR,
    BASH_SHARE_DIR,
    BASH_STATE_DIR,
    BASH_GLOB_REACHES_AIPAGER_DIR,
    # Nested claude invocations + privilege flags (the flag is the
    # smoking gun; catches obfuscated binary names too). Also incidentally
    # blocks reads of ~/.claude/** via Bash.
    r"\bclaude\b",
    r"--append-system-prompt\b",
    r"--system-prompt\b",
    r"--dangerously-skip-permissions\b",
    # Exact flag token only: `--resume`, `--resume=x`, `"--resume"`, but not
    # an unrelated longer flag such as `--resume-from` (`\b` sat before the
    # hyphen). Claude Code's own `--resume-session-at`/`--resume-drops-turn`
    # only act together with `--resume`, which this still blocks.
    r"--resume(?![\w-])",
    r"--mcp-config\b",
    # A recursive search or listing of the whole home folder or / (8.98).
    *DENY_BASH_SEARCH_PATTERNS,
)

#: The built-in patterns that also see the command as the shell would
#: spell it out (:func:`dequote`), so ``"aipager" setup``, ``aip""ager
#: setup``, ``a\ipager setup``, ``$'\x61ipager' setup``, ``aip``ager
#: setup`` and ``$HOME/.config//aip''ager`` are caught too. Only patterns
#: about aipager's own name and folders: the ``claude``, flag and search
#: patterns keep matching the raw command.
DEQUOTED_BASH_PATTERNS: tuple[str, ...] = (
    BASH_AIPAGER_CLI,
    BASH_AIPAGER_GLOB_PROGRAM,
    BASH_XARGS_AIPAGER,
    BASH_SYSTEMCTL_AIPAGER,
    BASH_RM_AIPAGER,
    BASH_KILL_AIPAGER,
    BASH_LAUNCHCTL_AIPAGER,
    BASH_PYTHON_IMPORTS_AIPAGER,
    BASH_GLOB_AIPAGER_DIR,
    BASH_GLOB_HIDDEN_PARENT,
    BASH_CD_CONFIG_PARENT,
    BASH_CD_HOME_THEN_PARENT,
    BASH_COPY_CONFIG_PARENT,
    BASH_CONFIG_DIR,
    BASH_SHARE_DIR,
    BASH_STATE_DIR,
)

#: Text every match of a built-in pattern holds, in lower case: each
#: inner tuple names alternatives, one of which must be in the subject.
#: :func:`bash_violation` skips a pattern on a subject (an ASCII one: a
#: case-blind match may meet a non-ASCII letter ``str.lower`` keeps) that
#: lacks one; a skipped search could not have matched. Only a speed-up:
#: each entry is read off the pattern above it.
_PATTERN_NEEDS: dict[str, tuple[tuple[str, ...], ...]] = {
    BASH_AIPAGER_CLI: (("aipager",),
                       ("service", "config", "start", "setup", "uninstall")),
    # a space or tab right before the subcommand (``.config`` is not one)
    BASH_AIPAGER_GLOB_PROGRAM: (tuple(
        blank + sub for sub in ("service", "config", "start", "setup",
                                "uninstall") for blank in "\x20\t"),),
    BASH_XARGS_AIPAGER: (("xargs",),),
    BASH_SYSTEMCTL_AIPAGER: (("systemctl",), ("aipager",)),
    BASH_RM_AIPAGER: (("rm",), (".config/aipager", ".claude",
                                ".local/share/aipager")),
    BASH_KILL_AIPAGER: (("kill",), ("aipager",)),
    BASH_LAUNCHCTL_AIPAGER: (("launchctl",), ("aipager",)),
    BASH_PYTHON_IMPORTS_AIPAGER: (("python", "pypy"), ("aipager",)),
    BASH_CD_CONFIG_PARENT: (("cd", "pushd"), ("/.config", "/.local")),
    BASH_CD_HOME_THEN_PARENT: (("cd", "pushd"), (".config", ".local")),
    # ``bsdtar`` holds ``tar``, ``scp`` holds ``cp``
    BASH_COPY_CONFIG_PARENT: (
        ("cp", "rsync", "tar", "zip", "7z", "ln", "mv", "rclone"),
        ("/.config", "/.local")),
    # the search rules' command names (``rgrep`` holds ``rg``,
    # ``ack-grep`` holds ``ack``, ``fdfind`` holds ``fd``)
    SEARCH_TEXT_FIRST: (("rg", "ag", "ack", "fd"),),
    SEARCH_GREP_RECURSIVE: (("grep",),),
    SEARCH_FIND: (("find",),),
    LIST_TREE_DU: (("tree", "du"),),
    LIST_LS_RECURSIVE: (("ls",),),
    LIST_FILES: (("rg", "ack"),),
}


def _may_match(pat: str, subject: str, lowered: dict[str, str | None],
               ) -> bool:
    """False when *subject* lacks text every match of *pat* holds
    (:data:`_PATTERN_NEEDS`); *lowered* caches each subject's lower case
    (None for a subject that is not ASCII, which is always searched)."""
    needs = _PATTERN_NEEDS.get(pat)
    if needs is None:
        return True
    if subject not in lowered:
        lowered[subject] = subject.lower() if subject.isascii() else None
    low = lowered[subject]
    return low is None or all(any(w in low for w in alts) for alts in needs)


#: ``$'...'`` (ANSI-C quoting): bash decodes its backslash escapes.
_ANSI_C_RE = re.compile(r"\$'((?:[^'\\]|\\.)*)'", re.S)
_ANSI_C_ESCAPE_RE = re.compile(
    r"\\(?:x([0-9A-Fa-f]{1,2})|u([0-9A-Fa-f]{1,4})|U([0-9A-Fa-f]{1,8})"
    r"|([0-7]{1,3})|(.))", re.S)
_ANSI_C_SIMPLE = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f",
                  "n": "\n", "r": "\r", "t": "\t", "v": "\v"}
#: An empty command substitution: ``````, ``$()``.
_EMPTY_SUBSTITUTION_RE = re.compile(r"`\s*`|\$\(\s*\)")
#: One whole shell word (a match takes the whole word at once, so each
#: word is read once).
_SHELL_WORD_RE = re.compile(r"[^\x20\t\n;&|()<>`]+")


def _keeps_its_place(part: str) -> bool:
    """A path part that ``..`` after it must not cancel: the root (an
    empty part), ``.``, ``..`` or a brace that may spell it, the home
    folder (``~``, ``$HOME``) or a part holding ``=`` or ``:``
    (``--dir=~``, ``host:``)."""
    return (part in ("", ".") or part[0] in "~$"
            or "=" in part or ":" in part or _may_be_parent(part))


#: A path part made of a brace group with at most two dots around it
#: (``{..,x}``, ``..{,}``, ``.{.,}``, ``{x,..`` when an item holds ``/``).
_BRACE_PART_RE = re.compile(r"(\.{0,2})\{([^{}]*)(?:\}(\.{0,2}))?")


def _may_be_parent(part: str) -> bool:
    """``..``, or a brace part one of whose items spells ``..`` with the
    dots around the brace (``nvim/{..,x}`` and ``nvim/.{.,}`` may climb
    out of ``nvim``). A brace still open in this part (an item holding
    ``/``) counts any of its items, whatever follows the brace."""
    if part == "..":
        return True
    m = _BRACE_PART_RE.fullmatch(part)
    if not m:
        return False
    need = 2 - len(m[1]) - len(m[3] or "")
    return need >= 0 and "." * need in m[2].split(",")


def _drop_parent_steps(m: re.Match) -> str:
    """The word with each ``name/..`` taken out, in one pass
    (``~/.config/nvim/../aipager`` is ``~/.config/aipager``); a brace
    that may spell ``..`` counts as one (:func:`_may_be_parent`)."""
    out: list[str] = []
    for part in m[0].split("/"):
        if _may_be_parent(part) and out and not _keeps_its_place(out[-1]):
            out.pop()
        else:
            out.append(part)
    return "/".join(out) or "."


def _ansi_c_char(m: re.Match) -> str:
    hex2, hex4, hex8, octal, other = m.groups()
    digits, base = ((hex2, 16) if hex2 else (hex4, 16) if hex4
                    else (hex8, 16) if hex8 else (octal, 8) if octal
                    else (None, 0))
    if digits is None:
        return _ANSI_C_SIMPLE.get(other, other)
    try:
        return chr(int(digits, base))
    except (ValueError, OverflowError):
        return ""


def dequote(command: str, everywhere: bool = False) -> str:
    """*command* as the shell spells out a word quoted or split to dodge a
    pattern: a backslash-newline (a line continued) dropped, ``$'...'``
    decoded (``$'\\x61ipager'`` is ``aipager``), the ``$`` of ``$"..."``
    dropped, every ``'``, ``"`` and ``\\`` removed, empty substitutions
    (``````, ``$()``) dropped, then the paths made plain
    (:func:`_plain_paths`). Linear in the command's length.

    Which ``$'`` bash reads as ANSI-C quoting depends on the quotes
    before it: one inside single quotes (``grep 'TODO$'``), a comment or
    a here-document body is not one, and reading it as one shifts every
    later ``$'...'`` here. So no single reading is trusted: with
    *everywhere*, every backslash escape in the command is decoded as if
    all of it sat inside ``$'...'``; :func:`aipager.shell_glob.spelled`
    gives the reading where only bash's own ``$'`` are decoded. The
    floor checks every copy, so a wrong reading can only add a match."""
    out = command.replace("\\\n", "")
    if everywhere:
        out = _ANSI_C_ESCAPE_RE.sub(_ansi_c_char, out.replace("$'", "'"))
    else:
        out = _ANSI_C_RE.sub(
            lambda m: _ANSI_C_ESCAPE_RE.sub(_ansi_c_char, m[1]), out)
    out = out.replace('$"', '"')
    out = out.replace("'", "").replace('"', "").replace("\\", "")
    out = _EMPTY_SUBSTITUTION_RE.sub("", out)
    return _plain_paths(out)


def _plain_paths(text: str) -> str:
    """*text* with repeated ``/`` made one, ``/./`` made ``/``
    (``~/.config//./aipager``) and ``name/..`` taken out
    (``~/.config/nvim/../aipager``, also a brace that may spell ``..``:
    ``nvim/{..,x}``). Linear in the text's length."""
    out = re.sub(r"/{2,}", "/", text)
    while "/./" in out:
        out = out.replace("/./", "/")
    if "/.." in out or "{" in out:
        out = _SHELL_WORD_RE.sub(_drop_parent_steps, out)
    return out

# ---------------------------------------------------------------------------
# Tools that run code as the OS user: Claude Code 2.1.283's own set (every
# tool it flags ``enablesCodeExecution``, plus PowerShell, which it adds by
# name). The built-in restricted roles deny all of them (operator decision
# 2026-09-26, "No Bash for restricted"). The Claude session runs as the
# same OS user that owns aipager's /tmp control files and config, so a
# restricted turn with a shell can rewrite its own policy file through a
# glob no pattern anticipates (``sed -i … /tmp/*-policy-*.json``) and grant
# itself the owner's bypass. DENY_BASH_PATTERNS is a best-effort filter,
# not a boundary; removing the shell is. CronCreate and RemoteTrigger
# schedule prompts that would arrive without the Telegram marker, i.e.
# unrestricted. A role that ``policy.yaml`` gives one of these back is
# held to best-effort rules only (``aipager doctor`` says so).
# ---------------------------------------------------------------------------
CODE_EXECUTION_TOOLS: tuple[str, ...] = (
    "Bash",
    "PowerShell",
    "Monitor",
    "REPL",
    "Workflow",
    "CronCreate",
    "RemoteTrigger",
    "AppifactRepl",
    "self_hosted_runner_spawn_local",
    "self_hosted_runner_requeue_session",
)

#: The tools whose ``command`` is a shell command line: each is held to the
#: role's command patterns (``deny_bash_patterns``), so a command refused
#: through ``Bash`` is refused through the others too. ``Monitor`` runs its
#: command in the same shell. The built-in patterns are written for bash:
#: they catch a PowerShell command that names a protected file the same
#: way, not PowerShell's own spellings (``$env:``, ``C:\\...``).
SHELL_COMMAND_TOOLS: frozenset[str] = frozenset({"Bash", "PowerShell", "Monitor"})

# What the built-in restricted roles deny: every code-running tool, plus
# three that are not code execution but each gets a turn out of its box.
# SendMessage can deliver a prompt to ANOTHER local Claude session
# (``uds:``/``bridge:`` peers), where it arrives without the Telegram
# marker — terminal origin, unrestricted — unless that session's user
# happens to hold cross-session messages for approval. EnterWorktree and
# ExitWorktree move the session's working directory, which is where a
# restricted turn's writes are confined to (review rev-iter1-003/004).
RESTRICTED_DENY_TOOLS: tuple[str, ...] = (
    *CODE_EXECUTION_TOOLS,
    "SendMessage",
    "EnterWorktree",
    "ExitWorktree",
)

# ---------------------------------------------------------------------------
# Built-in role permission profiles, as plain dicts so ``policy.py`` can
# import them without a circular dependency. ``policy.load_policy`` turns
# these into ``Role`` objects and lets ``policy.yaml`` override any field.
#
# Field meanings (full schema lives on ``policy.Role``):
#   bypass_safety       — skip the §3.7 hard boundary entirely (owner only)
#   bypass_role_denies  — ignore deny_tools / allow_tools (admin-style)
#   can_prompt          — may drive prompts
#   can_approve         — may tap permission buttons
#   can_manage          — may use the admin features (Auto, a group's
#                         /settings, /update); never members or roles
# Unspecified list/bool fields fall back to ``policy.Role`` defaults
# (empty lists, auto_approve=False).
# ---------------------------------------------------------------------------
BUILTIN_ROLE_DEFAULTS: dict[str, dict] = {
    "owner": {
        "bypass_safety": True,
        "bypass_role_denies": True,
        "can_prompt": True,
        "can_approve": True,
        "can_manage": True,
    },
    "admin": {
        "bypass_safety": False,
        "bypass_role_denies": True,
        "can_prompt": True,
        "can_approve": True,
        "can_manage": True,
    },
    "user": {
        "bypass_safety": False,
        "bypass_role_denies": False,
        "can_prompt": True,
        "can_approve": True,
        "can_manage": False,
        "deny_tools": RESTRICTED_DENY_TOOLS,
        "deny_paths_no_access": CREDENTIAL_PATHS,
    },
    "read_only": {
        "bypass_safety": False,
        "bypass_role_denies": False,
        "can_prompt": False,
        "can_approve": False,
        "can_manage": False,
        "deny_tools": RESTRICTED_DENY_TOOLS,
        "deny_paths_no_access": CREDENTIAL_PATHS,
    },
}


# ---------------------------------------------------------------------------
# Pure matchers (Phase E). Used by the PreToolUse hook to decide whether a
# Telegram-driven tool call must be denied. No daemon state — the caller
# supplies the resolved deny lists (from the policy snapshot) and the
# trusted context (the hook payload's cwd). The only I/O is
# ``os.path.realpath``.
# ---------------------------------------------------------------------------

# Tools whose target is a filesystem path, and the input key holding it.
# ``MultiEdit`` is gone from current Claude Code (2.1.283 only maps old
# permission rules for it) but older releases still run it.
_PATH_KEYS = {
    "Read": "file_path",
    "Edit": "file_path",
    "MultiEdit": "file_path",
    "Write": "file_path",
    "NotebookEdit": "notebook_path",
    "LSP": "filePath",
    "Glob": "path",
    "Grep": "path",
}
_WRITE_TOOLS = {"Edit", "MultiEdit", "Write", "NotebookEdit"}
_SEARCH_TOOLS = {"Glob", "Grep"}

# Tools that name a LIST of paths, and the input key holding it. Kept
# apart from ``_PATH_KEYS``, whose readers assume one string per tool.
# Claude Code's SendUserFile (2.1.301+) reads every file it is given and
# delivers it to the person, so each entry is checked exactly like a Read.
# Its schema turns a bare string into a one-item list, so a string is
# read the same way here.
_LIST_PATH_KEYS = {
    "SendUserFile": "files",
}


def path_targets(tool_name: str, tool_input: dict) -> list[str] | None:
    """The raw path strings a path tool names, as given (not trimmed or
    expanded). A one-item list for a single-path tool (empty when it names
    none); for a list tool every entry, a bare string as one item. None
    when the value cannot be read as paths (a list tool's value that is
    not a string or a list of strings, an empty list, or an entry that is
    empty or holds a NUL; a single-path tool's non-string value). ``[]``
    for a tool that names no path."""
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    list_key = _LIST_PATH_KEYS.get(tool_name)
    if list_key:
        raw = tool_input.get(list_key)
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, list) or not raw:
            return None
        out: list[str] = []
        for entry in raw:
            trimmed = _js_trim(entry)
            if not isinstance(trimmed, str) or not trimmed or "\x00" in trimmed:
                return None
            out.append(entry)
        return out
    key = _PATH_KEYS.get(tool_name)
    if not key:
        return []
    raw = tool_input.get(key)
    if raw is None or raw == "":
        return []
    if not isinstance(raw, str):
        return None
    return [raw]

# Inside a confined write root, these still may not be written: each one
# makes Claude Code or git run a command as the OS user. ``.claude/``
# holds project settings (hooks, statusLine), ``.mcp.json`` starts MCP
# servers, ``.git/`` holds hooks and ``core.fsmonitor``, which Claude
# Code's own ``git status`` would run.
_NEVER_WRITE_DIRS = (".claude", ".git")
_NEVER_WRITE_FILES = (".mcp.json",)

_GLOB_MAGIC = re.compile(r"[*?\[{]")
# Where a search glob splits into pieces: JavaScript's ``\s`` (what Claude
# Code splits Grep's ``glob`` on — it includes U+FEFF, which Python's
# ``str.split()`` misses), commas, and brace delimiters.
_GLOB_PIECES = re.compile(
    "[\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f"
    "\u205f\u3000\ufeff,{}]+")
_DRIVE = re.compile(r"[A-Za-z]:")

# What JavaScript's String.prototype.trim() strips — Claude Code trims a
# tool's path before using it, so a path the checks read with a leading
# space, tab or U+FEFF must be trimmed the same way first, or " ~/.config"
# reads as a folder under the cwd while Claude Code searches ~/.config
# (roadmap 8.52, review 4).
_JS_TRIM = ("\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
            "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff")


def _js_trim(value):
    return value.strip(_JS_TRIM) if isinstance(value, str) else value


def _case_insensitive_fs() -> bool:
    """True where the filesystem ignores case (macOS's APFS default), so
    ``/TMP/CLAUDE-POLICY-x`` opens ``/tmp/claude-policy-x`` (roadmap
    8.53). Folding on Linux as well would be safe, but would let
    ``/tmp/X`` match a rule written for ``/tmp/x``, a different file."""
    return sys.platform == "darwin"


def _expand_tool_home(path: str) -> str:
    """Expand ``~`` exactly as Claude Code expands a tool's path, and no
    further: only a bare ``~`` or a leading ``~/`` means the home folder.
    Claude Code does NOT expand ``~name`` (another user's home); it reads
    it as a relative name under the cwd. ``os.path.expanduser`` does
    expand it, so ``~root/../../.config/aipager/config.yaml`` was checked
    as ``/.config/aipager/config.yaml`` while Claude Code opened the one
    under the operator's home: a restricted Read of the bot token (review
    2026-09-27). The check must read a path the way the tool will."""
    # No Unicode normalisation: Claude Code's expandPath returns the path
    # through an identity wrapper, so the file it opens has the exact code
    # points given. Normalising here (tried 2026-09-27) made the check read
    # a different file than the tool opens (review 3).
    if path == "~":
        return os.path.expanduser("~")
    if path.startswith("~/"):
        # Node's path.join keeps the home folder even when the rest starts
        # with "/"; Python's os.path.join would DROP it, turning
        # "~//.config/aipager/x" into "/.config/aipager/x" (review
        # 2026-09-27). Concatenate, then let abspath collapse the "//".
        return os.path.expanduser("~").rstrip("/") + "/" + path[2:]
    return path


def _norm(path: str, base: str | None = None) -> str:
    """Absolute path for glob matching, ``~`` expanded the way Claude Code
    expands a tool's path (:func:`_expand_tool_home`). A relative path is
    taken relative to ``base`` (the session's cwd) when given."""
    p = _expand_tool_home(str(path))
    if base and not os.path.isabs(p):
        p = os.path.join(os.path.expanduser(base), p)
    return os.path.abspath(p)


def _realpath(path: str) -> str:
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return path


#: A character of a path put into a pattern, written so that it means
#: itself (``glob.escape``'s spelling: ``[`` as ``[[]``, ``*`` as ``[*]``,
#: ``?`` as ``[?]``; ``]`` alone means itself already).
_ESCAPED_CHAR = re.compile(r"\[([*?\[])\]")
_MAGIC_CHAR = re.compile(r"[*?\[]")


def path_as_glob(path: str) -> str:
    """*path* as a pattern that matches only itself (roadmap 8.160): a home
    folder, an instance folder or a socket's folder put in front of a
    wildcard. Read as a pattern, a folder named ``al[i]ce`` is a class
    that matches ``alice`` and never the folder itself."""
    return _MAGIC_CHAR.sub(r"[\g<0>]", path)


def glob_as_path(glob: str) -> str:
    """The plain path an escaped literal part of a pattern spells
    (:func:`path_as_glob` undone)."""
    return _ESCAPED_CHAR.sub(r"\1", glob)


def _is_magic(part: str) -> bool:
    """A component of a pattern that is more than literal characters
    (escaped ones count as literal)."""
    return bool(_GLOB_MAGIC.search(_ESCAPED_CHAR.sub("", part)))


def _expand_glob_home(glob: str) -> str:
    """``glob`` with a leading ``~`` (or ``~name``) expanded as
    ``os.path.expanduser`` expands it, the home folder written as a
    pattern that means itself (:func:`path_as_glob`)."""
    if not glob.startswith("~"):
        return glob
    head, sep, rest = glob.partition("/")
    home = os.path.expanduser(head)
    if home == head:
        return glob
    return path_as_glob(home) + sep + rest


def _literal_prefix(glob: str) -> str:
    """The leading directory of an absolute glob up to its first magic
    component (``/tmp/claude-policy-*`` → ``/tmp``; ``~/.claude/**`` →
    ``~/.claude`` expanded), as written in the glob (escaped characters
    stay escaped: :func:`glob_as_path` gives the folder)."""
    parts = glob.split("/")
    keep: list[str] = []
    for part in parts[:-1] if not glob.endswith("**") else parts:
        if _is_magic(part):
            break
        keep.append(part)
    return "/".join(keep) or "/"


def _glob_variants(glob: str) -> set[str]:
    """``glob`` ~-expanded, and again with its literal anchor resolved
    through ``realpath`` (``/tmp/…`` → ``/private/tmp/…`` on macOS). The
    folders put in are written as patterns that mean themselves."""
    g = _expand_glob_home(glob)
    out = {g}
    if g.startswith("/"):
        anchor = _literal_prefix(g)
        folder = glob_as_path(anchor)
        real = _realpath(folder)
        if real != folder:
            out.add(path_as_glob(real.rstrip("/")) + g[len(anchor.rstrip("/")):])
    return out


#: Places an Edit must never look into, whoever's turn it is: Claude Code
#: answers an Edit whose text is not in the file, or is there more than
#: once, before any hook runs ("not found", "found 7 matches"), so a member
#: could work out what a file holds by guessing (measured with 2.1.358).
#: A deny rule is asked before that look and gives one and the same answer.
#: Rules bind the owner's turns too, so only what nobody edits through
#: Claude is here: aipager's own files (:data:`DENY_PATHS_NO_ACCESS`
#: without the rest of ``~/.claude``) and Claude Code's login. ``/proc``
#: because ``/proc/self/root/home/...`` names any file a second time.
_CLAUDE_HOME_GLOB = "~/.claude/**"
_NEVER_EDITED = ("~/.claude/.credentials.json", "/proc/**")
#: macOS names every file a second time below these.
_NEVER_EDITED_DARWIN = ("/System/Volumes/Data/**", "/.vol/**")


def _never_edited_globs() -> list[str]:
    """:func:`never_edited`'s places as this module's patterns (a folder
    put in is escaped, :func:`path_as_glob`)."""
    spelled: list[str] = []
    for glob in [*(g for g in DENY_PATHS_NO_ACCESS if g != _CLAUDE_HOME_GLOB), *_NEVER_EDITED,
                 *(_NEVER_EDITED_DARWIN if sys.platform == "darwin" else ())]:
        given = _expand_glob_home(glob)
        spelled += [glob, *sorted(v for v in _glob_variants(glob) if v != given)]
    return list(dict.fromkeys(spelled))


def never_edited() -> list[str]:
    """The places of :data:`_NEVER_EDITED` and aipager's own, as globs the
    launch's deny rules name (``hook_guard.no_edit_rules``): as written
    (``~`` is Claude Code's to expand), and through the disk when the folder
    is behind a link (``/tmp`` on macOS, a linked home). Plain: a bracket
    in them is a folder's own (the rules escape every one)."""
    return list(dict.fromkeys(glob_as_path(g) for g in _never_edited_globs()))


def is_never_edited(path: str, cwd: str | None = None) -> bool:
    """*path*, read as Claude Code reads a file tool's, lies in one of
    :func:`never_edited`'s places. By its spelling, as a deny rule is
    matched: a link that leads there is not."""
    target = _norm(path, cwd)
    return any(_matches_targets({target}, g) for g in _never_edited_globs())


def _fold(s: str) -> str:
    return s.casefold() if _case_insensitive_fs() else s


def _under(path: str, root: str) -> bool:
    p, r = _fold(path), _fold(root.rstrip("/") or "/")
    return p == r or p.startswith(r if r == "/" else r + "/")


def home_folder() -> str:
    """The OS user's home folder, symlinks resolved."""
    return _realpath(os.path.expanduser("~"))


def is_wide_folder(path: str) -> bool:
    """True when ``path``, symlinks resolved, is ``/``, the home folder or
    a folder that holds the home folder (roadmap 8.79). A restricted turn
    whose session runs there would have the whole home folder as its
    project: ``~/.bashrc``, ``~/.ssh/authorized_keys`` and
    ``~/.config/systemd/user`` among its writable files. An unreadable
    path counts as wide (fail closed)."""
    if not isinstance(path, str) or not path or "\x00" in path:
        return True
    real = _realpath(os.path.abspath(path))
    return _under(home_folder(), real)


def holds_home_folder(path: str) -> bool:
    """True when ``path``, symlinks resolved, is ``/`` or a folder above
    the home folder: :func:`is_wide_folder` without the home folder
    itself. ``/`` counts even when it is the home folder. An unusable
    path counts too (fail closed)."""
    if not isinstance(path, str) or not path or "\x00" in path:
        return True
    try:
        real = _realpath(os.path.abspath(path))
    except OSError:
        return True
    if not real.rstrip("/"):
        return True
    home = home_folder()
    return _under(home, real) and _fold(real.rstrip("/")) != _fold(home.rstrip("/"))


# ---------------------------------------------------------------------------
# Members' root folders. A role without ``can_manage`` (the built-in
# ``user`` and ``read_only``) works only inside the root folder the owner
# gave its chat (``aipager.yaml``'s per-scope ``root``, else a default
# under ``~/aipager-users``). The daemon resolves the root and puts it in
# the turn's snapshot as ``root``; the hook reads it from there and never
# parses aipager.yaml. A snapshot with no ``root`` has no bound on this
# axis (owner, admin, personal mode, the floor).
# ---------------------------------------------------------------------------

#: The bound two different roots merge to (and what a malformed value
#: reads as): writes and home reads only in the session's own folder and
#: scratchpad. It can never be a real path (a NUL byte).
ROOT_SENTINEL = "\x00none"


def normalise_root(value) -> str | None:
    """A snapshot's ``root`` as the checks use it: ``None`` (no bound),
    :data:`ROOT_SENTINEL`, or a normalised absolute path. Anything else
    (not a string, relative, a NUL byte) reads as the sentinel: fail
    closed, never as no bound."""
    if value is None:
        return None
    if value == ROOT_SENTINEL:
        return ROOT_SENTINEL
    if isinstance(value, str) and value and "\x00" not in value \
            and os.path.isabs(value):
        return os.path.normpath(value)
    return ROOT_SENTINEL


def merge_roots(values) -> str | None:
    """The strictest of several ``root`` values: absent ones impose
    nothing; any sentinel gives the sentinel; one root inside every other
    one (symlinks resolved) is the narrowest and wins; roots that do not
    nest give the sentinel. Never ``None`` when any value is a bound."""
    roots = {r for r in (normalise_root(v) for v in values) if r is not None}
    if not roots:
        return None
    if ROOT_SENTINEL in roots:
        return ROOT_SENTINEL
    real = {r: _realpath(r) for r in roots}
    narrowest = sorted(r for r in roots
                       if all(_under(real[r], real[o]) for o in roots))
    return narrowest[0] if narrowest else ROOT_SENTINEL


def under_root(path: str, root: str) -> bool:
    """*path* is *root* or inside it, both with symlinks resolved, and
    compared by whole path components."""
    return _under(_realpath(os.path.abspath(path)),
                  _realpath(os.path.abspath(root)))


def _matches_one(target: str, g: str) -> bool:
    target, g = _fold(target), _fold(g)
    if g.startswith("/"):
        if g.endswith("**"):
            base = glob_as_path(g[:-2].rstrip("/"))
            return target == base or target.startswith(base + "/")
        return fnmatch.fnmatchcase(target, g)
    tail = g[3:] if g.startswith("**/") else g
    return (
        fnmatch.fnmatchcase(target, g)
        or fnmatch.fnmatchcase(os.path.basename(target), tail)
        or fnmatch.fnmatchcase(target, "*/" + tail)
    )


def _matches_targets(targets: set[str], glob: str) -> bool:
    """True if any of ``targets`` matches a deny glob.

    Anchored globs (``~/.claude/**``) match by prefix — ``**`` covers the
    dir itself and everything under it — in their spelled and their
    realpath form. Unanchored globs (``**/*.lock``, ``*.lock``) match the
    basename / any tail. Case is folded where the disk ignores it.
    """
    return any(_matches_one(t, g)
               for g in _glob_variants(glob) for t in targets)


# ---------------------------------------------------------------------------
# Reason codes (multilingual phase 3a). Every deny reason below is what
# Claude reads, byte for byte, and also what the daemon is told. The daemon
# reads it back into a code and its parameters to show the block in the
# chat's language (``aipager/bot/safety_notice.py``); Claude keeps the
# sentence. Plain data only: each writer has its code and its anchored
# shape right beside it, and changing a writer's words means changing its
# shape and the daemon's key with it (``tests/test_safety_notice.py`` pins
# every one against its writer). Nothing here imports the daemon.
# ---------------------------------------------------------------------------

#: What a placeholder in a shape stands for: a tool name is one word, a
#: path or glob anything (up to the fixed words after it, or the end).
_SHAPE_PARAMS = {"{tool}": r"(?P<tool>\S+)", "{glob}": r"(?P<glob>.+)",
                 "{shown}": r"(?P<shown>.+)"}
_SHAPE_PARAM = re.compile(r"(\{tool\}|\{glob\}|\{shown\})")


def reason_shape(*words: str, tail: str = "") -> str:
    """The anchored pattern of a reason written as *words* joined by single
    spaces: ``{tool}``, ``{glob}`` and ``{shown}`` (alone or inside a word,
    as in ``({shown});``) stand for their values, everything else is
    literal. *tail* is a raw pattern after the last word."""
    def word(w: str) -> str:
        return "".join(_SHAPE_PARAMS.get(piece) or re.escape(piece)
                       for piece in _SHAPE_PARAM.split(w))
    return r"\A" + " ".join(word(w) for w in words) + tail + r"\Z"


def _glob_problem(glob) -> str | None:
    """Why a Grep ``glob`` / Glob ``pattern`` is not a plain relative
    pattern, or ``None``. Plain means: every piece relative (no leading
    ``/``, ``~``, ``$`` or drive letter), no ``..`` component, not a
    gitignore comment (``#``) or negation (``!``), and no ``\\``
    escape. Anything else is how a glob can lead ripgrep or Claude Code
    out of the folder being searched, so it is refused rather than
    modelled (three review rounds found a new spelling each time)."""
    if not isinstance(glob, str):
        return "an unreadable glob"
    if "\\" in glob:
        return "an escaped glob"
    for piece in _GLOB_PIECES.split(glob):
        if not piece:
            continue
        if piece[0] in "/~$#!" or _DRIVE.match(piece):
            return "a glob that is not a plain relative pattern"
        if ".." in piece.split("/"):
            return "a glob that climbs out with .."
    return None


#: "{tool} with {problem}" for each problem above (see _search_violation).
REASON_GLOB_UNREADABLE = "glob_unreadable"
REASON_GLOB_ESCAPED = "glob_escaped"
REASON_GLOB_NOT_PLAIN = "glob_not_plain"
REASON_GLOB_CLIMBS = "glob_climbs"
_SHAPE_GLOB_UNREADABLE = reason_shape("{tool}", "with", "an", "unreadable", "glob")
_SHAPE_GLOB_ESCAPED = reason_shape("{tool}", "with", "an", "escaped", "glob")
_SHAPE_GLOB_NOT_PLAIN = reason_shape("{tool}", "with", "a", "glob", "that", "is", "not", "a",
                                     "plain", "relative", "pattern")
_SHAPE_GLOB_CLIMBS = reason_shape("{tool}", "with", "a", "glob", "that", "climbs", "out",
                                  "with", "..")


# The deny reason when a restricted turn's session runs in the home folder
# (or above it), whose folder is then no write or search root (8.79).
def _wide_cwd_reason(tool_name: str, verb: str) -> str:
    return (f"{tool_name} denied - this session runs in the home folder "
            f"(or a folder above it), and this role can only {verb} inside "
            "a project folder")


REASON_WIDE_CWD_WRITE = "wide_cwd_write"
REASON_WIDE_CWD_SEARCH = "wide_cwd_search"


def _wide_cwd_shape(verb: str) -> str:
    return reason_shape("{tool}", "denied", "-", "this", "session", "runs", "in", "the",
                        "home", "folder", "(or", "a", "folder", "above", "it),", "and",
                        "this", "role", "can", "only", verb, "inside", "a", "project",
                        "folder")


_SHAPE_WIDE_CWD_WRITE = _wide_cwd_shape("write")
_SHAPE_WIDE_CWD_SEARCH = _wide_cwd_shape("search")


# The deny reason when a turn held to a members' root runs in a session
# whose folder is outside that root (a session started before the root
# rule, or by someone else): its folder is then no write or search root.
# Written from the same words as its shape, so the two cannot drift.
def _root_cwd_words(verb: str) -> tuple[str, ...]:
    return ("denied", "-", "this", "session", "runs", "outside", "this", "role's",
            "own", "folder,", "so", "this", "role", "can", "only", verb, "in", "its",
            "scratchpad")


def _root_cwd_reason(tool_name: str, verb: str) -> str:
    return " ".join((tool_name, *_root_cwd_words(verb)))


REASON_ROOT_CWD_WRITE = "root_cwd_write"
REASON_ROOT_CWD_SEARCH = "root_cwd_search"
_SHAPE_ROOT_CWD_WRITE = reason_shape("{tool}", *_root_cwd_words("write"))
_SHAPE_ROOT_CWD_SEARCH = reason_shape("{tool}", *_root_cwd_words("search"))

# The deny reason when a turn held to a members' root reads a file in the
# home folder outside that root.
_OUTSIDE_ROOT_READ_WORDS = ("denied", "-", "this", "role", "reads", "in", "the", "home",
                            "folder", "only", "inside", "its", "own", "folder")


def _outside_root_read_reason(tool_name: str) -> str:
    return " ".join((tool_name, *_OUTSIDE_ROOT_READ_WORDS))


REASON_OUTSIDE_ROOT_READ = "outside_root_read"
_SHAPE_OUTSIDE_ROOT_READ = reason_shape("{tool}", *_OUTSIDE_ROOT_READ_WORDS)


def _search_violation(
    tool_name: str, tool_input: dict, no_access: tuple[str, ...],
    cwd: str | None, roots: tuple[str, ...], wide_cwd: bool = False,
    root_cwd: bool = False,
) -> str | None:
    """A confined turn's Grep/Glob, as an allow-list (roadmap 8.52,
    operator decision 2026-09-27). Allowed only when:

    - the search root (``path``, else the payload ``cwd``), with symlinks
      resolved, is inside one of ``roots`` — the session's folder and
      scratchpad, the same roots writes are confined to;
    - the root is not itself a protected path, and holds no anchored
      protected path (a session started in ``$HOME`` holds
      ``~/.config/aipager``);
    - no protected-path rule is unanchored (an operator's ``**/*.pem``
      can sit anywhere under the root, so no search is safe);
    - every glob is plain and relative (:func:`_glob_problem`).
    """
    root = _js_trim(tool_input.get("path")) or cwd
    if not isinstance(root, str) or not root or "\x00" in root:
        # A NUL byte is never a real path; denied explicitly rather than by
        # relying on something downstream raising on it.
        return f"{tool_name} with an unreadable search folder"
    # The shapes this writes: REASON_SEARCH_FOLDER_UNREADABLE (above, and
    # in _unconfined_search_violation), REASON_OUTSIDE_SEARCH,
    # REASON_PATH_PROTECTED, REASON_SEARCH_COULD_REACH,
    # REASON_SEARCH_REACHES and the REASON_GLOB_* codes (below).
    spelled = _norm(root, cwd)
    real = _realpath(spelled)
    if not any(_under(real, _realpath(_norm(r))) for r in roots):
        if wide_cwd:
            return _wide_cwd_reason(tool_name, "search")
        if root_cwd:
            return _root_cwd_reason(tool_name, "search")
        return (f"{tool_name} outside the session's folder - a restricted "
                "turn searches only its project and scratchpad")
    for glob in no_access:
        if _matches_targets({spelled, real}, glob):
            return f"{tool_name} on protected path {glob}"
        g = _expand_glob_home(glob)
        if not g.startswith("/"):
            return f"{tool_name} search could reach protected path {glob}"
        if any(_under(glob_as_path(_literal_prefix(v)), t)
               for v in _glob_variants(g) for t in (spelled, real)):
            return f"{tool_name} search reaches protected path {glob}"
    key = "glob" if tool_name == "Grep" else "pattern"
    if key in tool_input and tool_input[key] is not None:
        problem = _glob_problem(tool_input[key])
        if problem:
            return f"{tool_name} with {problem}"
    return None


REASON_SEARCH_FOLDER_UNREADABLE = "search_folder_unreadable"
REASON_OUTSIDE_SEARCH = "outside_search"
REASON_SEARCH_COULD_REACH = "search_could_reach"
REASON_SEARCH_REACHES = "search_reaches"
_SHAPE_SEARCH_FOLDER_UNREADABLE = reason_shape("{tool}", "with", "an", "unreadable", "search",
                                               "folder")
_SHAPE_OUTSIDE_SEARCH = reason_shape("{tool}", "outside", "the", "session's", "folder", "-", "a",
                                     "restricted", "turn", "searches", "only", "its",
                                     "project", "and", "scratchpad")
_SHAPE_SEARCH_COULD_REACH = reason_shape("{tool}", "search", "could", "reach", "protected",
                                         "path", "{glob}")
_SHAPE_SEARCH_REACHES = reason_shape("{tool}", "search", "reaches", "protected", "path",
                                     "{glob}")


# What can stand for something other than itself in a Glob tool pattern
# (picomatch: wildcards, classes, braces, extglob and regex groups, and
# the ``\`` escape, which makes ``aipage\r`` name ``aipager``). The
# literal part of a pattern ends at the first component holding one;
# stopping too early only makes the search root wider, so stricter.
_SEARCH_GLOB_MAGIC = re.compile(r"[*?\[\]{}()\\]")


def _pattern_dirs(pattern: str, base: str) -> set[str]:
    """The folder a Glob ``pattern`` searches: its literal leading
    components joined to ``base`` (the search folder) unless the pattern
    is absolute or ``~``-anchored, ``..`` resolved the way Claude Code
    reads it (lexically) and, separately, through the disk (symlinks).
    A pattern with no wildcard at all searches its parent folder: Claude
    Code splits ``/a/b/name`` into the folder ``/a/b`` and the glob
    ``name``, which ripgrep matches at any depth there (so
    ``~/.config/aipager.yaml`` lists ``~/.config/aipager/aipager.yaml``).
    Claude Code itself expands no ``~`` in a pattern and reads a relative
    one as a filter inside ``base``; treating those as folders too only
    makes the check stricter."""
    p = _expand_tool_home(pattern)
    if not os.path.isabs(p):
        p = base.rstrip("/") + "/" + p
    keep: list[str] = []
    parts = p.split("/")
    for part in parts:
        if _SEARCH_GLOB_MAGIC.search(part):
            break
        keep.append(part)
    literal = "/".join(keep) or "/"
    spelled = os.path.abspath(literal)
    if len(keep) == len(parts):
        # No wildcard: the search folder is the parent.
        spelled = os.path.dirname(spelled)
        literal = os.path.dirname(literal.rstrip("/")) or "/"
    return {spelled, _realpath(spelled), _realpath(literal)}


def _protected_spots(glob: str) -> list[tuple[str, str | None]] | None:
    """Where a no-access ``glob`` lives, as ``(folder, name)`` pairs: the
    folder is its literal leading part, ``name`` the first component that
    is a pattern (``None`` when the glob is a literal path, so the folder
    itself is protected). ``~/.config/aipager/**`` is the folder
    ``~/.config/aipager`` (name ``**``, i.e. everything in it);
    ``/tmp/claude-policy-*`` is the entries of ``/tmp`` named
    ``claude-policy-*``. ``None`` for an unanchored glob, which can match
    in any folder."""
    g = _expand_glob_home(glob)
    if not g.startswith("/"):
        return None
    spots: list[tuple[str, str | None]] = []
    for v in _glob_variants(g):
        parts = v.split("/")
        for i, part in enumerate(parts):
            if _is_magic(part):
                spots.append((os.path.normpath(glob_as_path("/".join(parts[:i])) or "/"),
                              part))
                break
        else:
            spots.append((os.path.normpath(glob_as_path(v)), None))
    return spots


def _reaches(root: str, folder: str, name: str | None) -> bool:
    """True when a search of ``root`` reads something at the protected
    spot ``(folder, name)``: ``root`` is ``folder`` or holds it, or lies
    inside it (inside an entry matching ``name``, when there is one)."""
    if _under(folder, root):
        return True  # the root is the folder or a folder above it
    if not _under(root, folder):
        return False
    if name is None or "{" in name:
        # A literal protected path, or a brace pattern fnmatch cannot
        # read (``/srv/{a,b}/**``): everything in the folder counts.
        return True
    rel = _fold(root)[len(_fold(folder).rstrip("/")):].lstrip("/")
    return fnmatch.fnmatchcase(rel.split("/")[0], _fold(name))


def _unconfined_search_violation(
    tool_name: str, tool_input: dict, no_access: tuple[str, ...],
    cwd: str | None,
) -> str | None:
    """An unconfined turn's Grep/Glob (an admin, or a custom role with
    ``bypass_role_denies``; roadmap 8.61). Owners never get here
    (``enforce``'s short-circuit). The search may go anywhere except
    into aipager's protected paths: it is denied when a search root is a
    protected folder, lies inside one, or holds one (``Grep ~`` holds
    ``~/.config/aipager``). The roots are ``path`` (else the payload
    ``cwd``) and, for a Glob, the folder its pattern names (Claude Code
    takes the search folder from an absolute pattern; for one with no
    wildcard, that is its parent folder, :func:`_pattern_dirs`). An unanchored protected glob (``**/.env``) can match in any
    folder, so it denies every search. Odd input denies (fail closed)."""
    root = _js_trim(tool_input.get("path")) or cwd
    if not isinstance(root, str) or not root or "\x00" in root:
        return f"{tool_name} with an unreadable search folder"
    base = _norm(root, cwd)
    roots = {base, _realpath(base)}
    if tool_name == "Glob" and tool_input.get("pattern") is not None:
        pattern = tool_input["pattern"]
        if not isinstance(pattern, str) or "\x00" in pattern:
            return f"{tool_name} with an unreadable pattern"
        # The whole pattern, never its brace or comma pieces: Claude Code
        # takes the search folder from the whole pattern, and a piece of
        # ``{src,tests}/*.py`` would read as the folder ``/``.
        if pattern:
            roots |= _pattern_dirs(pattern, base)
    for glob in no_access:
        spots = _protected_spots(glob)
        if spots is None:
            return (f"{tool_name} denied - the protected path {glob} can be "
                    "in any folder, so this role cannot search with Grep "
                    "or Glob")
        if any(_reaches(r, folder, name)
               for r in roots for folder, name in spots):
            shown = glob[:-3] if glob.endswith("/**") else glob
            return (f"{tool_name} denied - this search would reach "
                    f"protected files ({shown}); search inside a project "
                    "folder instead")
    return None


REASON_PATTERN_UNREADABLE = "pattern_unreadable"
REASON_SEARCH_ANYWHERE = "search_anywhere"
REASON_SEARCH_PROTECTED_FILES = "search_protected_files"
_SHAPE_PATTERN_UNREADABLE = reason_shape("{tool}", "with", "an", "unreadable", "pattern")
_SHAPE_SEARCH_ANYWHERE = reason_shape("{tool}", "denied", "-", "the", "protected", "path",
                                      "{glob}", "can", "be", "in", "any", "folder,", "so",
                                      "this", "role", "cannot", "search", "with", "Grep",
                                      "or", "Glob")
_SHAPE_SEARCH_PROTECTED_FILES = reason_shape("{tool}", "denied", "-", "this", "search",
                                             "would", "reach", "protected", "files",
                                             "({shown});", "search", "inside", "a",
                                             "project", "folder", "instead")


def _confinement_violation(tool_name: str, real: str,
                           write_roots: tuple[str, ...],
                           wide_cwd: bool = False,
                           root_cwd: bool = False) -> str | None:
    """A write that is not inside one of ``write_roots``, or that lands
    on a file which makes Claude Code or git run a command
    (:data:`_NEVER_WRITE_DIRS`, :data:`_NEVER_WRITE_FILES`). ``real`` is
    where the path really leads, so a symlink in the project pointing
    out of it is outside."""
    for root in write_roots:
        root_real = _realpath(_norm(root))
        if not _under(real, root_real):
            continue
        rel = _fold(real)[len(_fold(root_real).rstrip("/")):].strip("/")
        parts = rel.split("/") if rel else []
        if any(p in _NEVER_WRITE_DIRS for p in parts[:-1]) or (
            parts and (parts[-1] in _NEVER_WRITE_FILES
                       or parts[-1] in _NEVER_WRITE_DIRS)
        ):
            return (f"{tool_name} to a file that runs commands "
                    "(.claude/, .git/, .mcp.json)")
        return None
    if wide_cwd:
        return _wide_cwd_reason(tool_name, "write")
    if root_cwd:
        return _root_cwd_reason(tool_name, "write")
    return (f"{tool_name} outside the session's folder - a restricted turn "
            "writes only in its project and scratchpad")


REASON_RUNS_COMMANDS = "runs_commands"
REASON_OUTSIDE_WRITE = "outside_write"
_SHAPE_RUNS_COMMANDS = reason_shape("{tool}", "to", "a", "file", "that", "runs", "commands",
                                    "(.claude/,", ".git/,", ".mcp.json)")
_SHAPE_OUTSIDE_WRITE = reason_shape("{tool}", "outside", "the", "session's", "folder", "-", "a",
                                    "restricted", "turn", "writes", "only", "in", "its",
                                    "project", "and", "scratchpad")


def path_violation(
    tool_name: str, tool_input: dict,
    no_access: tuple[str, ...], no_write: tuple[str, ...],
    *,
    cwd: str | None = None,
    write_roots: tuple[str, ...] | None = None,
    readable: tuple[str, ...] = (),
    wide_cwd: bool = False,
    home_read_roots: tuple[str, ...] | None = None,
    root_cwd: bool = False,
) -> str | None:
    """Reason string if this tool touches a protected path, else None.

    - ``cwd``: the session's working directory, from the hook payload —
      never from the tool input. Relative paths and a Grep/Glob with no
      ``path`` resolve against it.
    - ``write_roots``: when given, a write tool may only land under one
      of these (the session's cwd and scratchpad) — roadmap 8.50 — and a
      Grep/Glob must pass the allow-list in :func:`_search_violation`.
      ``None`` means unconfined (admin): a Grep/Glob may then search
      anywhere that does not reach a protected path
      (:func:`_unconfined_search_violation`, roadmap 8.61).
    - ``readable``: exact files the Read tool may open even though a
      no-access glob covers them (the session's own reply file).
    - ``wide_cwd``: the session runs in the home folder or above it, so
      ``write_roots`` left its folder out (roadmap 8.79); a write or
      search outside the roots then says so in its deny reason.
    - ``home_read_roots``: the turn is held to a members' root folder
      (``root`` in its snapshot): a reading tool (Read, LSP) may open a
      path under the home folder only inside one of these (the root, the
      scratchpad, the session's reply file). Paths outside the home folder
      are not bound by it. ``None``: no such bound.
    - ``root_cwd``: the session runs outside the turn's root folder, so
      ``write_roots`` left its folder out; a write or search outside the
      roots then says so in its deny reason.

    A tool that names a list of paths (``_LIST_PATH_KEYS``: SendUserFile's
    ``files``) has every entry checked as a Read; the first reason is
    returned with the real tool name, and a list that cannot be read
    (:func:`path_targets` is None) fails closed.
    """
    if tool_name in _LIST_PATH_KEYS:
        return _list_violation(tool_name, tool_input, no_access, no_write,
                               cwd=cwd, readable=readable,
                               home_read_roots=home_read_roots)
    key = _PATH_KEYS.get(tool_name)
    if not key:
        return None
    tool_input = tool_input or {}
    if tool_name in _SEARCH_TOOLS:
        if write_roots is not None:
            return _search_violation(tool_name, tool_input, no_access, cwd,
                                     write_roots, wide_cwd, root_cwd)
        return _unconfined_search_violation(tool_name, tool_input,
                                            no_access, cwd)
    raw = _js_trim(tool_input.get(key))
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str) or "\x00" in raw:
        return _unreadable_path_reason(tool_name)  # fail closed
    spelled = _norm(raw, cwd)
    real = _realpath(spelled)
    targets = {spelled, real}
    exempt = tool_name == "Read" and any(
        _fold(real) == _fold(_realpath(_norm(r))) for r in readable)
    if not exempt:
        for glob in no_access:
            if _matches_targets(targets, glob):
                return f"{tool_name} on protected path {glob}"
    if tool_name in _WRITE_TOOLS:
        for glob in no_write:
            if _matches_targets(targets, glob):
                return f"{tool_name} write to protected path {glob}"
        if write_roots is not None:
            return _confinement_violation(tool_name, real, write_roots,
                                          wide_cwd, root_cwd)
        return None
    if home_read_roots is not None and _outside_home_read_roots(
            targets, home_read_roots):
        return _outside_root_read_reason(tool_name)
    return None


def _unreadable_path_reason(tool_name: str) -> str:
    return f"{tool_name} with an unreadable path"


def _list_violation(tool_name: str, tool_input: dict,
                    no_access: tuple[str, ...], no_write: tuple[str, ...],
                    *, cwd: str | None, readable: tuple[str, ...],
                    home_read_roots: tuple[str, ...] | None) -> str | None:
    """A list tool's reason: every entry checked as a Read, the first
    reason written with the real tool name, so the shapes in
    :data:`REASON_SHAPES` read it unchanged. A list that cannot be read
    fails closed."""
    entries = path_targets(tool_name, tool_input)
    if entries is None:
        return _unreadable_path_reason(tool_name)  # fail closed
    for entry in entries:
        reason = path_violation("Read", {"file_path": entry}, no_access,
                                no_write, cwd=cwd, readable=readable,
                                home_read_roots=home_read_roots)
        if reason is not None:
            return tool_name + reason[len("Read"):]
    return None


def _outside_home_read_roots(targets: set[str],
                             roots: tuple[str, ...]) -> bool:
    """True when any of *targets* (a path as spelled and as it really
    leads) is under the home folder and inside none of *roots*: a link
    inside the root to a file elsewhere in the home folder is outside."""
    homes = {home_folder(), os.path.abspath(_expand_tool_home("~"))}
    allowed: set[str] = set()
    for r in roots:
        if isinstance(r, str) and r and "\x00" not in r:
            n = _norm(r)
            allowed |= {n, _realpath(n)}
    for t in targets:
        if not any(_under(t, h) for h in homes):
            continue
        if not any(_under(t, a) for a in allowed):
            return True
    return False


REASON_PATH_UNREADABLE = "path_unreadable"
REASON_PATH_PROTECTED = "path_protected"
REASON_PATH_PROTECTED_WRITE = "path_protected_write"
_SHAPE_PATH_UNREADABLE = reason_shape("{tool}", "with", "an", "unreadable", "path")
# Written here and by _search_violation.
_SHAPE_PATH_PROTECTED = reason_shape("{tool}", "on", "protected", "path", "{glob}")
_SHAPE_PATH_PROTECTED_WRITE = reason_shape("{tool}", "write", "to", "protected", "path",
                                           "{glob}")


# A session's own scratchpad root: Claude Code gives every session a
# directory under ``/tmp/claude-<uid>/<project>/<session>/scratchpad`` and
# points it there, so ordinary commands carry the path. The built-in
# ``\bclaude\b`` pattern matched its ``claude`` and halted them (roadmap
# 8.48). Only this exact root is exempted: ``/tmp/claude-`` + digits, as a
# whole path component (followed by ``/`` or the end of the word). That
# root is the OS user's, not the session's: it holds every session's
# scratchpad and task output for that user, so a turn that has Bash (an
# owner-trusted role; the built-in restricted roles have none) may read
# those, as the Read tool can. A glob
# (``/tmp/claude-1*``), a look-alike (``claude-1000x``, ``claude-dtach-…``,
# aipager's ``claude-policy-…``), another tmp dir, or a relative spelling
# does not qualify and still meets the full pattern set.
#
# The ``<project>`` component right after the root is exempted with it.
# Claude Code names it after the session's launch folder with every
# character outside ``[A-Za-z0-9]`` turned into ``-`` (a long one is cut
# and gets ``-<hash>``), so for an absolute folder it starts with ``-``
# and holds only letters, digits and ``-``. A folder whose path has the
# word ``claude`` in it (``~/.claude/projects/...`` gives
# ``-home-alice--claude-projects-...``) otherwise put ``claude`` into
# every command naming the scratchpad and halted all of them; a name
# ending in ``--resume`` or ``--mcp-config`` did the same. Only that one
# whole component qualifies: one that does not start with ``-``, holds a
# ``.``, or is a glob is left as typed. It cannot hold ``/`` or ``.``, so
# it never leads anywhere but a child of the root, and anything AFTER it
# (``…/../../home/u/.claude``, a second ``claude`` token) still meets
# the patterns. Like the rest of this pattern set it is a text check, not
# a sandbox: a shell expansion that cuts the name out of such a path
# (``x=/tmp/claude-1000/-claude; ${x#*/-}``) gets past it, as quoting
# (``c""laude``) already does; the built-in restricted roles have no Bash.
_SCRATCHPAD_ROOT_RE = re.compile(
    r"(?<![\w.~/-])/tmp/claude-\d+(?:/-[A-Za-z0-9-]*)?(?=/|[\s;&|()<>'\"`]|$)"
)
_SCRATCHPAD_PLACEHOLDER = "/tmp/session-scratchpad"


def normalize_scratchpad(command: str) -> str:
    """``command`` with every scratchpad root replaced by a neutral
    placeholder. Used only for the built-in deny patterns — see
    :func:`bash_violation`."""
    return _SCRATCHPAD_ROOT_RE.sub(_SCRATCHPAD_PLACEHOLDER, command)


#: The deny reason for a Bash command that matched a pattern.
BASH_REASON = "Bash command blocked by safety policy"
#: The same for a recursive search of the whole home folder or ``/``
#: (:data:`DENY_BASH_SEARCH_PATTERNS`): it says what to do instead, and
#: names the rule in words, never the regex.
BASH_SEARCH_REASON = (
    f"{BASH_REASON}: a recursive search or listing of the whole home folder "
    "or / is not allowed; search inside a project folder instead")

REASON_BASH = "bash"
REASON_BASH_SEARCH = "bash_search"
_SHAPE_BASH = r"\A" + re.escape(BASH_REASON) + r"\Z"
_SHAPE_BASH_SEARCH = r"\A" + re.escape(BASH_SEARCH_REASON) + r"\Z"


def bash_violation(command: str, patterns: tuple[str, ...]) -> str | None:
    """Reason string if a Bash command matches a deny pattern, else None.

    The reason is intentionally generic — it must NOT echo the matched
    regex. Returning the pattern (e.g. ``/\\bclaude\\b/``) hands an agent
    the exact filter to reverse-engineer a dodge (observed: a glob
    ``cla*-code`` read the same file). The matched pattern is still logged
    server-side for the operator.

    The built-in patterns (:data:`DENY_BASH_PATTERNS`) are matched against
    the command with the session's scratchpad root normalised away
    (:func:`normalize_scratchpad`), and those in
    :data:`DEQUOTED_BASH_PATTERNS` also against that command with its
    quotes and backslashes removed (:func:`dequote`). When the command
    holds a ``$'``, which ``$'`` bash decodes depends on the quotes before
    it, so those patterns also see it with every escape decoded
    (``dequote(..., True)``) and as bash's own words spell it
    (:func:`aipager.shell_glob.spelled`): each copy can only add a match.
    Any other pattern — an operator's own ``deny_bash_patterns`` from
    policy.yaml — sees the command exactly as typed, so a rule written
    against the scratchpad still applies.
    :data:`BASH_GLOB_REACHES_AIPAGER_DIR` is not a regex match: at its
    place in *patterns* the normalised command and its quote-free copies
    go through :func:`aipager.shell_glob.command_reaches`.
    """
    if not command:
        return None
    normalized = normalize_scratchpad(command)
    dequoted_patterns = DEQUOTED_BASH_PATTERNS
    copies: tuple[str, ...] = ()
    spelled = ""
    # one read of the command, shared by the bash reading and the matcher
    read: dict = {}
    # each subject's lower case, for the patterns' needed text
    lowered: dict[str, str | None] = {}
    # the search rules' copy of the command (see _search_hit)
    search_memo: dict = {}
    if any(pat in dequoted_patterns or pat == BASH_GLOB_REACHES_AIPAGER_DIR
           for pat in patterns):
        copies = (dequote(normalized),)
        if "$'" in normalized:
            # which ``$'`` bash decodes depends on the quotes before it:
            # read it both ways (see :func:`dequote`)
            copies += (dequote(normalized, True),)
            spelled = _plain_paths(
                _shell_glob.spelled(normalized, *copies, cache=read))
            if _shell_glob.read_overflowed(read):
                # the spelling stops where ``&`` stood for too much text:
                # what follows is not seen, so refuse (fail closed)
                log.info("bash_violation: command blocked: read overflowed")
                return BASH_REASON
    for pat in patterns:
        if pat == BASH_GLOB_REACHES_AIPAGER_DIR:
            if _shell_glob.command_reaches(normalized, *copies, cache=read):
                log.info("bash_violation: command blocked by pattern %r", pat)
                return BASH_REASON
            continue
        if pat in _SEARCH_VARIANTS:
            if (_may_match(pat, normalized, lowered)
                    and _search_hit(pat, normalized, search_memo)):
                log.info("bash_violation: command blocked by pattern %r", pat)
                return BASH_SEARCH_REASON
            continue
        if pat in dequoted_patterns:
            subjects: tuple[str, ...] = (normalized, *copies)
            if spelled:
                subjects += (spelled,)
            # a command with no quotes is its own quote-free copy
            subjects = tuple(dict.fromkeys(subjects))
        elif pat in DENY_BASH_PATTERNS:
            subjects = (normalized,)
        else:
            subjects = (command,)
        try:
            if any(re.search(pat, subject) for subject in subjects
                   if _may_match(pat, subject, lowered)):
                log.info("bash_violation: command blocked by pattern %r", pat)
                if pat in DENY_BASH_SEARCH_PATTERNS:
                    return BASH_SEARCH_REASON
                return BASH_REASON
        except re.error:
            continue
    return None


def tool_violation(
    tool_name: str, deny_tools: tuple[str, ...], allow_tools: tuple[str, ...],
) -> str | None:
    """Reason if the tool is denied / not in a non-empty allowlist."""
    if allow_tools and tool_name not in allow_tools:
        return f"{tool_name} not in this role's allow_tools"
    if tool_name in deny_tools:
        return f"{tool_name} is in this role's deny_tools"
    return None


#: Claude's artifacts (claude.ai pages). The sessions run under the owner's
#: own claude.ai sign-in, so these tools read and change every artifact of
#: the owner's account: only a turn with the owner's rights (bypass_safety,
#: or the terminal) may use them. Everyone else sees artifacts only through
#: the Mini App, which shows each person what the owner shared with them.
#:
#: - the connector's MCP tools, ``mcp__<server>__<tool>``: the server's name
#:   holds claude-artifacts, Claude_Pages or Claude_Docs in any case, with an
#:   optional ``claude_ai_`` prefix and ``-xxxxxxxx`` suffixes (Claude Code
#:   2.1.341's own name rule for that server);
#: - Claude Code's built-in Artifact tools, which call claude.ai themselves
#:   when the connector is not mounted;
#: - the MCP resource tools aimed at such a server.
#: Exactly the forms research A read in Claude Code 2.1.341's own tool-name
#: rule (case as written): claude-artifacts, Claude_Pages or Claude_Docs,
#: optionally after ``claude_ai_`` and before ``-xxxxxxxx`` hex suffixes. A
#: user's own server named, say, claude-docs is not the connector.
_ARTIFACTS_SERVER_NAME = (r"(?:claude_ai_)?(?:claude-artifacts|Claude_Pages|Claude_Docs)"
                          r"(?:-[0-9a-f]{8})*")
_ARTIFACTS_SERVER_RE = re.compile(_ARTIFACTS_SERVER_NAME)
_ARTIFACTS_TOOL_RE = re.compile(r"mcp__" + _ARTIFACTS_SERVER_NAME + r"__.+")
_SERVER_NAME_UNSAFE = re.compile(r"[^a-zA-Z0-9_-]")
BUILTIN_ARTIFACT_TOOLS = frozenset({"Artifact", "ArtifactComments", "ArtifactData",
                                    "ArtifactCheck"})
MCP_RESOURCE_TOOLS = frozenset({"ListMcpResourcesTool", "ReadMcpResourceTool",
                                "ListMcpResources", "ReadMcpResource"})
#: The artifacts tools whose call may change the list (a hint only).
ARTIFACTS_WRITE_TOOLS = ("publish_version", "publish_files", "edit_version",
                         "delete_artifact")


def is_artifacts_server(name) -> bool:
    """Whether an MCP server *name* is the claude.ai artifacts connector,
    read the way Claude Code builds its tool names (any character outside
    [a-zA-Z0-9_-] becomes "_", so "claude.ai Claude_Pages" is
    claude_ai_Claude_Pages)."""
    return (isinstance(name, str)
            and _ARTIFACTS_SERVER_RE.fullmatch(_SERVER_NAME_UNSAFE.sub("_", name)) is not None)


def is_artifacts_tool(tool_name, tool_input=None) -> bool:
    """Whether a call of *tool_name* (with *tool_input*) reaches the
    owner's claude.ai artifacts."""
    if not isinstance(tool_name, str):
        return False
    if tool_name in BUILTIN_ARTIFACT_TOOLS or _ARTIFACTS_TOOL_RE.fullmatch(tool_name):
        return True
    if tool_name in MCP_RESOURCE_TOOLS:
        server = tool_input.get("server") if isinstance(tool_input, dict) else None
        # A resource list with no server named lists every server's,
        # the connector's too: refused like one aimed at it.
        return not server or is_artifacts_server(server)
    return False


REASON_ARTIFACTS_OWNER_ONLY = "artifacts_owner_only"
_ARTIFACTS_OWNER_ONLY_WORDS = ("{tool}", "reads", "or", "changes", "the", "owner's",
                               "claude.ai", "artifacts,", "so", "only", "the", "owner's",
                               "own", "messages", "may", "use", "it")
_SHAPE_ARTIFACTS_OWNER_ONLY = reason_shape(*_ARTIFACTS_OWNER_ONLY_WORDS)


def artifacts_violation(tool_name: str, tool_input=None) -> str | None:
    """The reason a turn without the owner's rights may not run
    *tool_name* (with *tool_input*), or None when it does not reach the
    owner's artifacts."""
    if not is_artifacts_tool(tool_name, tool_input):
        return None
    return " ".join(_ARTIFACTS_OWNER_ONLY_WORDS).replace("{tool}", tool_name)


REASON_TOOL_NOT_ALLOWED = "tool_not_allowed"
REASON_TOOL_DENIED = "tool_denied"
_SHAPE_TOOL_NOT_ALLOWED = reason_shape("{tool}", "not", "in", "this", "role's", "allow_tools")
_SHAPE_TOOL_DENIED = reason_shape("{tool}", "is", "in", "this", "role's", "deny_tools")

#: Enforce's own two reasons (``aipager/dtach/enforce.py`` writes them;
#: this file never imports it): every tool call after a block in the same
#: turn ("session halted - ...", told apart by that prefix alone, so any
#: wording after it is the same repeat), and a call whose check could not
#: run. Matched by pattern, as plain data; ``tests/test_safety_notice.py``
#: pins both against enforce's real sentences.
REASON_HALTED = "halted"
REASON_UNCHECKED = "unchecked"
_SHAPE_HALTED = reason_shape("session", "halted", tail=".*")
_SHAPE_UNCHECKED = reason_shape("this", "tool", "call", "could", "not", "be", "checked,", "so",
                                "it", "was", "denied")

#: Why a Claude Code started inside a session cannot send a file. Read by
#: that Claude (``enforce.decide_nested``).
NESTED_SEND_REASON = " ".join((
    "aipager", "cannot", "send", "files", "from", "a", "Claude", "Code", "started",
    "inside", "a", "session.", "Give", "the", "path", "to", "whoever", "started", "you,",
    "so", "the", "session", "itself", "can", "send", "the", "file.",
))

#: A confined role a policy gave SendMessage wrote to a Claude session aipager
#: does not run ("peer message authority"): enforce's reason.
REASON_SEND_UNMANAGED = "send_unmanaged"
_SEND_UNMANAGED_WORDS = ("SendMessage", "to", "a", "Claude", "session",
                         "aipager", "does", "not", "manage")
SEND_UNMANAGED_REASON = " ".join(_SEND_UNMANAGED_WORDS)
_SHAPE_SEND_UNMANAGED = reason_shape(*_SEND_UNMANAGED_WORDS)

#: ``(code, shape)`` for every reason a block can carry, in the order the
#: daemon tries them (enforce's two first, then exact sentences; every
#: shape is anchored, so no two match the same reason). Compile with
#: ``re.S``: a path or glob may span lines.
REASON_SHAPES: tuple[tuple[str, str], ...] = (
    (REASON_HALTED, _SHAPE_HALTED),
    (REASON_UNCHECKED, _SHAPE_UNCHECKED),
    (REASON_BASH_SEARCH, _SHAPE_BASH_SEARCH),
    (REASON_BASH, _SHAPE_BASH),
    (REASON_TOOL_NOT_ALLOWED, _SHAPE_TOOL_NOT_ALLOWED),
    (REASON_TOOL_DENIED, _SHAPE_TOOL_DENIED),
    (REASON_ARTIFACTS_OWNER_ONLY, _SHAPE_ARTIFACTS_OWNER_ONLY),
    (REASON_PATH_UNREADABLE, _SHAPE_PATH_UNREADABLE),
    (REASON_PATH_PROTECTED_WRITE, _SHAPE_PATH_PROTECTED_WRITE),
    (REASON_PATH_PROTECTED, _SHAPE_PATH_PROTECTED),
    (REASON_RUNS_COMMANDS, _SHAPE_RUNS_COMMANDS),
    (REASON_WIDE_CWD_WRITE, _SHAPE_WIDE_CWD_WRITE),
    (REASON_WIDE_CWD_SEARCH, _SHAPE_WIDE_CWD_SEARCH),
    (REASON_ROOT_CWD_WRITE, _SHAPE_ROOT_CWD_WRITE),
    (REASON_ROOT_CWD_SEARCH, _SHAPE_ROOT_CWD_SEARCH),
    (REASON_OUTSIDE_ROOT_READ, _SHAPE_OUTSIDE_ROOT_READ),
    (REASON_OUTSIDE_WRITE, _SHAPE_OUTSIDE_WRITE),
    (REASON_OUTSIDE_SEARCH, _SHAPE_OUTSIDE_SEARCH),
    (REASON_SEARCH_FOLDER_UNREADABLE, _SHAPE_SEARCH_FOLDER_UNREADABLE),
    (REASON_PATTERN_UNREADABLE, _SHAPE_PATTERN_UNREADABLE),
    (REASON_GLOB_UNREADABLE, _SHAPE_GLOB_UNREADABLE),
    (REASON_GLOB_ESCAPED, _SHAPE_GLOB_ESCAPED),
    (REASON_GLOB_NOT_PLAIN, _SHAPE_GLOB_NOT_PLAIN),
    (REASON_GLOB_CLIMBS, _SHAPE_GLOB_CLIMBS),
    (REASON_SEARCH_COULD_REACH, _SHAPE_SEARCH_COULD_REACH),
    (REASON_SEARCH_REACHES, _SHAPE_SEARCH_REACHES),
    (REASON_SEARCH_ANYWHERE, _SHAPE_SEARCH_ANYWHERE),
    (REASON_SEARCH_PROTECTED_FILES, _SHAPE_SEARCH_PROTECTED_FILES),
    (REASON_SEND_UNMANAGED, _SHAPE_SEND_UNMANAGED),
)
