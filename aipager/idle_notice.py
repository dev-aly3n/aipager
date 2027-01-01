"""The rights of a turn a cross-session notice of Claude Code's starts.

A session can ask to be told when another one goes idle (SendMessage with
``notify_when_idle``). Claude Code then starts a turn in the asking session
with a prompt of its own, ``[Cross-session idle notice] "<target>", ...``,
which quotes the end of the watched session's last answer. Its transcript
row names no origin. Before 2026-12-24 aipager took it for a prompt nobody
sent: the floor after a Telegram turn (an owner's session was halted), and
no rules at all after a turn typed in the terminal, although it holds
another session's words.

Such a turn runs with the strictest of:

- the rights of the call that asked for the notice, recorded when it was
  allowed (:func:`record_request`) and used once;
- the rights of every turn of the watched session the notice may quote,
  which that session's own hook recorded when they ended
  (:func:`note_turn_end`, :func:`rights_since`).

So the watched session never gains anything, and an owner's session
watching another of the owner's goes on. When any of it cannot be told (no
request, a target that is not one session of aipager's on this machine, a
turn that never ended properly) the turn is *unproven*: the peer floor and
no new agents, and ``enforce`` refuses softly, so the session is not halted.

The hook works it out when the notice's own UserPromptSubmit fires
(:func:`settle`; measured with 2.1.358: a notice never joins a running
turn, it waits and starts one of its own, and the hook fires then) and marks
the session. The mark holds every tool call from then on, whatever the
transcript shows so far: the notice's row may not be written yet, and what
the turn itself writes there is text the watched session can influence. It
ends when the transcript proves that the turn did (``enforce._notice_over``).

Imported by the hook: standard library and other hook-side modules only,
never ``aipager.i18n``. Nothing here raises.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path

from aipager import own_files

log = logging.getLogger(__name__)

#: Any notice of Claude Code's about another session. Only the idle one's
#: text is known (below); any other is unproven.
_NOTICE_RE = re.compile(r"\[Cross-session\x20[a-z][a-z\x20-]{0,30}\x20notice\]")
#: The idle notice, and the one that says no signal came. Claude Code puts
#: the target in as the asking call named it (``to``).
_IDLE_RE = re.compile(
    r'\[Cross-session\x20idle\x20notice\]\x20(No\x20idle\x20signal\x20arrived\x20from\x20)?'
    r'"([^"\n]{1,256})"')
#: What stands before the other session's words.
_QUOTES_RE = re.compile(r"Its\x20harness\x20reports:")

#: A name can carry the reference a listing shows: ``worker [3fa9c1]``.
_REF_RE = re.compile(r"\x20\[[0-9a-f]{4,16}\]\Z")
_SOCKET_RE = re.compile(r"\Auds:.*/(\d{1,10})\.sock\Z", re.S)
_RECORD_RE = re.compile(r"\A(\d{1,10})\.json\Z")

REQUEST_PREFIX = "idle-"

#: How many of a session's turns are remembered. A request older than all
#: of them is unproven.
TURNS_MAX = 48
_TURNS_MAX_BYTES = 4 * 1024 * 1024
#: Claude's session records read to find a target by its name.
_RECORDS_MAX = 512
_RECORD_MAX_BYTES = 256 * 1024
_MARK_MAX_BYTES = 256 * 1024
#: How much of the asking session's transcript is read for the time the
#: notice was queued.
_QUEUE_TAIL_BYTES = 4 * 1024 * 1024


def is_notice(text) -> bool:
    """*text* opens as one of Claude Code's cross-session notices. Only a
    claim: ``enforce`` also reads who Claude Code recorded as its author."""
    return isinstance(text, str) and _NOTICE_RE.match(text) is not None


def _parse(text: str) -> tuple[str, bool] | None:
    """``(target, quotes)`` of an idle notice, else None."""
    m = _IDLE_RE.match(text)
    if m is None:
        return None
    return m.group(2), m.group(1) is None or _QUOTES_RE.search(text) is not None


def unproven_rules() -> dict:
    """The peer floor, and no agent either: what one is told would come
    back into the session's job as its own."""
    from aipager.policy_snapshot import peer_floor_snapshot, safety_rules
    rules = safety_rules(peer_floor_snapshot())
    rules["deny_tools"] = sorted({*rules["deny_tools"], "Agent", "Task"})
    return rules


# ---- the asking session ---------------------------------------------------------

def record_request(session: str, data: dict, rules: dict, authors) -> None:
    """An allowed SendMessage asked to be told when its target goes idle:
    keep the call's rights and which session of aipager's the target is."""
    from aipager.policy_snapshot import write_pin
    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict) or tool_input.get("notify_when_idle") is not True:
        return
    to, call = tool_input.get("to"), data.get("tool_use_id")
    if not session or not isinstance(to, str) or not isinstance(call, str):
        return
    write_pin(session, REQUEST_PREFIX + call, {
        "rules": rules, "at": time.time(), "authors": list(authors)[:8],
        "to": to, "watched": _session_of(to)})


def drop_request(session: str, tool_use_id) -> None:
    """The call failed: nothing was asked for."""
    from aipager.policy_snapshot import drop_pin
    if session and isinstance(tool_use_id, str):
        drop_pin(session, REQUEST_PREFIX + tool_use_id)


def _session_of(to: str) -> str | None:
    """The aipager session a SendMessage target names, or None when it is
    not exactly one that can be told (another machine, a plain Claude Code
    session, two of one name, no ``/proc``). A name with a listing's
    reference is one of several that had it: which one the reference means
    is Claude Code's to know, and the name alone may be another's by now."""
    if _REF_RE.search(to):
        return None
    m = _SOCKET_RE.match(to)
    if m:
        rec = _record(int(m.group(1)))
        pids = ([int(m.group(1))] if rec is not None
                and rec.get("messagingSocketPath") == to[len("uds:"):] else [])
    else:
        pids = _pids_named(to)
    if len(pids) != 1:
        return None
    try:
        env = Path(f"/proc/{pids[0]}/environ").read_bytes()
    except OSError:
        return None
    key = b"CLAUDE_DTACH_SESSION="
    names = [p[len(key):] for p in env.split(b"\0") if p.startswith(key)]
    return names[0].decode("utf-8", "replace") if len(names) == 1 and names[0] else None


def _sessions_dir() -> Path:
    root = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    return (Path(root) if root else Path.home() / ".claude") / "sessions"


def _record(pid: int) -> dict | None:
    """Claude Code's own record of its running process *pid*."""
    try:
        fd = os.open(_sessions_dir() / f"{pid}.json", os.O_RDONLY
                     | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as fh:
            rec = json.loads(fh.read(_RECORD_MAX_BYTES + 1))
    except (OSError, ValueError, RecursionError):
        return None
    return rec if isinstance(rec, dict) else None


def _pids_named(name: str) -> list[int]:
    """The running Claude Code processes whose session record has *name*.
    More records than are read: none (it cannot be told)."""
    try:
        found = [m for m in map(_RECORD_RE.match, os.listdir(_sessions_dir())) if m]
    except OSError:
        return []
    if len(found) > _RECORDS_MAX:
        return []
    out = []
    for m in found:
        pid = int(m.group(1))
        rec = _record(pid)
        if (rec is not None and rec.get("name") == name
                and os.path.exists(f"/proc/{pid}")):
            out.append(pid)
    return out


# ---- the watched session --------------------------------------------------------
#
# ``claude-policy-<session>.turns``, beside the session's snapshot and under
# the same protected name: when each prompt came, and, once its turn ended,
# the rights that turn had and who drove it. ``{"rules": {key: rules},
# "turns": [{"at", "end", "key", "authors"}]}``: *end* None while it runs,
# *key* None when its rights are not known. Written under the session's
# snapshot lock.

def _turns_path(session: str) -> Path:
    from aipager.policy_snapshot import snapshot_path
    return snapshot_path(session).with_suffix(".turns")


def _is_time(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _read_own(path: Path, limit: int):
    """The JSON in *path*, a file of this user's; an ``OSError`` or a
    ``ValueError`` when there is none to trust."""
    return json.loads(own_files.read(path, limit))


def _write_own(path: Path, value) -> None:
    own_files.write(path, json.dumps(value))


def _turns_lost() -> tuple[list[dict], dict]:
    """The record of turns that nobody can read any more: one turn up to
    now whose rights are not known, so nothing before is proven."""
    return [{"at": 0.0, "end": time.time(), "key": None}], {}


def _read_turns(session: str) -> tuple[list[dict], dict]:
    """``(turns, rules)``; both empty when there is no usable file."""
    try:
        raw = _read_own(_turns_path(session), _TURNS_MAX_BYTES)
    except own_files.NotOurs:
        return _turns_lost()
    except (OSError, ValueError, RecursionError):
        return [], {}
    turns = raw.get("turns") if isinstance(raw, dict) else None
    rules = raw.get("rules") if isinstance(raw, dict) else None
    if not isinstance(turns, list) or not isinstance(rules, dict):
        return [], {}
    for t in turns:
        if (not isinstance(t, dict) or not _is_time(t.get("at"))
                or not (t.get("end") is None or _is_time(t["end"]))):
            return [], {}
    return turns, rules


def _write_turns(session: str, turns: list[dict], rules: dict) -> None:
    turns = turns[-TURNS_MAX:]
    used = {t.get("key") for t in turns}
    try:
        _write_own(_turns_path(session), {"turns": turns, "rules": {
            k: v for k, v in rules.items() if k in used}})
    except OSError:
        # Never an old record beside a turn it does not name.
        log.debug("could not record a turn of %s", session, exc_info=True)
        clear_turns(session)


def clear_turns(session: str) -> None:
    try:
        _turns_path(session).unlink(missing_ok=True)
    except OSError:
        pass


def _update_turns(session: str, change) -> None:
    from aipager.policy_snapshot import snapshot_lock
    try:
        with snapshot_lock(session, timeout=1.0) as held:
            if not held:  # incomplete: nothing is proven by it
                _write_turns(session, *_turns_lost())
                return
            turns, rules = _read_turns(session)
            change(turns, rules)
            _write_turns(session, turns, rules)
    except Exception:
        log.debug("could not record a turn of %s", session, exc_info=True)
        clear_turns(session)


def note_prompt(session: str, *, running: bool) -> None:
    """A prompt of *session* came (its UserPromptSubmit). *running*: a turn
    may still run. If none does, a turn that never ended (an interrupt fires
    no Stop) did so with rights nobody recorded."""
    now = time.time()

    def change(turns, _rules):
        if not running:
            for t in turns:
                if t["end"] is None:
                    t["end"] = now
        turns.append({"at": now, "end": None, "key": None})
    if session:
        _update_turns(session, change)


def _rules_key(rules: dict) -> str:
    return hashlib.sha256(json.dumps(rules, sort_keys=True).encode()).hexdigest()[:16]


def narrow(session: str, narrowed) -> bool:
    """Live reload: hold the rights kept here, of the turns that ended and
    of a notice's own, to what their authors may still do. *narrowed*
    ``(rules, authors)`` gives the narrower rules, or None. True when any
    were."""
    done = []

    def change(turns, rules):
        for t in turns:
            new = narrowed(rules.get(t.get("key")), t.get("authors"))
            if new is not None:
                t["key"] = _rules_key(new)
                rules[t["key"]] = new
                done.append(t)
    if _read_turns(session)[0]:
        _update_turns(session, change)
    from aipager.policy_snapshot import snapshot_lock
    with snapshot_lock(session, timeout=1.0):
        # Never an old mark written over the next notice's (:func:`settle`).
        mark = read_mark(session)
        new = narrowed(mark.get("rules"), mark.get("authors")) if mark else None
        if new is not None:
            _write_mark(session, {**mark, "rules": new})
            done.append(mark)
    return bool(done)


def note_turn_end(session: str, turn_rules: dict, earlier=None, authors=()) -> None:
    """A turn of *session* ended (its Stop), having had *turn_rules*: those
    of every prompt that came since the last end (each joined the turn, or
    waits in Claude Code's queue and has narrowed it already). When several
    did, one may have been a turn of its own that an interrupt ended with no
    Stop: then *earlier*, the rights of the turns before this one
    (``earlier_turns``), count too."""
    from aipager.policy_snapshot import _strictest_rules, safety_rules
    now = time.time()

    def change(turns, rules):
        ended = [t for t in turns if t["end"] is None]
        kept = safety_rules(turn_rules)
        if len(ended) > 1 and isinstance(earlier, dict):
            kept = _strictest_rules([kept, safety_rules(earlier)])
        if kept.get("bypass_safety") is True and kept.get("root") is None:
            from aipager.peer_auth import UNRESTRICTED_RULES
            kept = safety_rules(UNRESTRICTED_RULES)  # its lists say nothing
        key = _rules_key(kept)
        rules[key] = kept
        if not ended:
            # A turn no prompt hook announced: a message out of the queue.
            ended = [{"at": now, "end": None, "key": None}]
            turns += ended
        for t in ended:
            t["end"], t["key"], t["authors"] = now, key, list(authors)[:8]
    if session:
        _update_turns(session, change)


def rights_since(session: str, asked: float, told: float) -> dict | None:
    """The strictest rights of *session*'s turns a notice can quote: asked
    for at *asked*, sent at *told*. That is every turn that ended since
    *asked*, and the last one before it (an idle session answers at once).
    None when one of them is not known."""
    from aipager.policy_snapshot import _strictest_rules, _well_formed_rules
    turns, rules = _read_turns(session)
    turns = [t for t in turns if t["at"] <= told]
    before = [t for t in turns if t["end"] is not None and t["end"] < asked]
    since = [t for t in turns if t["end"] is None or t["end"] >= asked]
    if not before and len(turns) >= TURNS_MAX:
        return None  # older ones may be gone
    if before:
        last = max(t["end"] for t in before)
        since += [t for t in before if t["end"] == last]
    parts = [rules.get(t.get("key")) if t["end"] is not None else None for t in since]
    if not parts or not all(_well_formed_rules(r) for r in parts):
        return None
    return _strictest_rules(parts)


# ---- the notice ------------------------------------------------------------------
#
# ``claude-policy-<session>.notice``, protected like the record above: the
# notice that started the session's turn. ``{"shas": [of its text], "start":
# the transcript's size then, "rules": None when unproven, "authors",
# "stopped": its Stop fired, "next": a prompt came since, "waited": a call
# waited in vain for the turn's end to be written, "over": it holds nothing
# any more, and says only that these notices had their turn}``.

def text_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _mark_path(session: str) -> Path:
    from aipager.policy_snapshot import snapshot_path
    return snapshot_path(session).with_suffix(".notice")


def read_mark(session: str) -> dict | None:
    """The mark of *session*'s notice turn, or None. ``{}`` when there is
    one that cannot be read: it holds the session, unproven."""
    if not session or "\0" in str(session):
        return None  # no file can have that name
    try:
        mark = _read_own(_mark_path(session), _MARK_MAX_BYTES)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        return {}
    return mark if isinstance(mark, dict) else {}


def _write_mark(session: str, mark: dict) -> bool:
    try:
        _write_own(_mark_path(session), mark)
        return True
    except OSError:
        log.debug("could not mark a notice turn of %s", session, exc_info=True)
        return False


def _hold_unread(session: str) -> None:
    """The mark could not be written (a full disk): leave an empty one in
    its place, which reads as one that cannot be read."""
    try:
        own_files.touch(_mark_path(session))
    except own_files.NotOurs:
        pass                 # what is there cannot be read: it holds as it is
    except OSError:
        clear_mark(session)  # never an older notice's


def clear_mark(session: str) -> None:
    try:
        _mark_path(session).unlink(missing_ok=True)
    except OSError:
        pass


def hold_linked_mark(session: str) -> None:
    """A mark that is not to be trusted becomes one that cannot be read,
    for good: see ``policy_snapshot.hold_linked_rules``."""
    if own_files.foreign(_mark_path(session)):
        _write_mark(session, {})


def marked_with(session: str, text: str) -> bool:
    """The mark in place is the one of the notice *text*."""
    return text_sha(text) in ((read_mark(session) or {}).get("shas") or ())


def _change_mark(session: str, mark: dict, new: dict | None) -> None:
    """Replace *mark* (as read) by *new*, or drop it; never another one
    that came meanwhile."""
    from aipager.policy_snapshot import snapshot_lock
    with snapshot_lock(session, timeout=1.0):
        if read_mark(session) != mark:
            return
        if new is None:
            # One with a second name is only said to be in the way: which
            # session's it is cannot be told (:func:`own_files.foreign`).
            if not own_files.foreign(_mark_path(session)):
                clear_mark(session)
        else:
            _write_mark(session, new)


def holds(mark: dict | None) -> bool:
    """*mark* (:func:`read_mark`) says that a notice's turn may still run."""
    return mark is not None and mark.get("over") is not True


def note_stop(session: str, *, failed: bool = False) -> None:
    """The Stop of *session*'s turn fired. The mark stays: a Stop another
    hook blocks sends the same turn on. Not a *failed* one (an API error's
    StopFailure): that ends the turn for certain, and Claude Code may write
    no row for its end (2.1.336). A mark that cannot be read names no turn
    the transcript could show the end of: it goes now."""
    mark = read_mark(session)
    if holds(mark):
        _change_mark(session, mark, {**mark, "stopped": True, "waited": False,
                                     "over": failed}
                     if mark.get("shas") else None)


def next_prompt(session: str, over, *, running: bool) -> None:
    """A prompt came. Nothing but the transcript (*over*, called with the
    mark) tells whether it starts a turn of its own: the notice's may still
    run, also after its Stop."""
    mark = read_mark(session)
    if not holds(mark):
        return
    new = {**mark, "next": True, "waited": False}
    done = over(new) if mark.get("shas") else not running
    _change_mark(session, mark, None if done else new)


def note_waited(session: str, mark: dict) -> None:
    _change_mark(session, mark, {**mark, "waited": True})


def settle(session: str, text: str, transcript_path) -> None:
    """The notice *text* starts a turn of *session*: work out its rights and
    mark the session with them. Uses up the request it answers. Whatever
    fails leaves it unproven."""
    from aipager.policy_snapshot import _strictest_rules, snapshot_lock, turn_is_open
    try:
        found = _rights_of(session, text, transcript_path)
    except Exception:
        log.debug("could not settle a notice of %s", session, exc_info=True)
        found = None
    try:
        start = os.stat(transcript_path).st_size
    except FileNotFoundError:
        start = 0
    except (OSError, TypeError, ValueError):
        start = None
    found = found or {"rules": None, "authors": []}
    shas = [text_sha(text)]
    old = read_mark(session)
    if old is not None and old.get("stopped") is not True and turn_is_open(session):
        # The notice before it: cut off with no Stop, or still running.
        shas += [s for s in old.get("shas") or () if isinstance(s, str)][:7]
        found = {"rules": _strictest_rules([found["rules"], old["rules"]])
                 if found["rules"] and old.get("rules") else None,
                 "authors": [*found["authors"], *(old.get("authors") or ())][:8]}
    mark = {**found, "shas": shas, "start": start, "stopped": False}
    with snapshot_lock(session, timeout=1.0):
        if not _write_mark(session, mark):
            _hold_unread(session)


def _rights_of(session: str, text: str, transcript_path) -> dict | None:
    from aipager.policy_snapshot import _strictest_rules, _well_formed_rules
    parsed = _parse(text)
    if parsed is None:
        return None
    target, quotes = parsed
    asked = _take_request(session, target)
    if not asked:
        return None
    parts = [r.get("rules") for r in asked]
    if not all(_well_formed_rules(r) for r in parts):
        return None
    if quotes:
        told = _queued_at(transcript_path, text)
        if told is None or any(told < r["at"] for r in asked):
            told = time.time()  # that line is an older notice's, word for word
        for r in asked:
            watched, at = r.get("watched"), r.get("at")
            seen = (rights_since(watched, at, told)
                    if isinstance(watched, str) and watched and _is_time(at) else None)
            if seen is None:
                return None
            parts.append(seen)
    authors = [a for r in asked for a in r.get("authors") or ()
               if isinstance(a, int) and not isinstance(a, bool)]
    return {"rules": _strictest_rules(parts), "authors": list(dict.fromkeys(authors))[:8]}


def _take_request(session: str, target: str) -> list[dict]:
    """The requests of *session* for *target* that are open. Several: which
    of them this notice answers cannot be told, so all of them count, and
    the oldest is used up."""
    from aipager.policy_snapshot import drop_pin, pins_dir, read_pin
    try:
        names = [n[:-len(".json")] for n in os.listdir(pins_dir(session))
                 if n.startswith(REQUEST_PREFIX) and n.endswith(".json")]
    except OSError:
        return []
    found = []
    for name in names:
        rec = read_pin(session, name)
        if isinstance(rec, dict) and rec.get("to") == target and _is_time(rec.get("at")):
            found.append((rec["at"], name, rec))
    found.sort(key=lambda f: f[:2])
    if found:
        drop_pin(session, found[0][1])
    return [rec for _at, _name, rec in found]


def _queued_at(path, text: str) -> float | None:
    """When Claude Code queued the notice (its ``enqueue`` line), or None."""
    from datetime import datetime
    if not isinstance(path, str) or not path:
        return None
    try:
        with open(path, "rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            fh.seek(max(0, size - _QUEUE_TAIL_BYTES))
            lines = fh.read(_QUEUE_TAIL_BYTES).split(b"\n")
    except OSError:
        return None
    for raw in reversed(lines):
        if b'"enqueue"' not in raw or b"[Cross-session " not in raw:
            continue
        try:
            entry = json.loads(raw)
            if (entry.get("type") == "queue-operation" and entry.get("content") == text
                    and entry.get("operation") == "enqueue"):
                return datetime.fromisoformat(
                    entry["timestamp"].replace("Z", "+00:00")).timestamp()
        except (ValueError, KeyError, AttributeError, RecursionError):
            continue
    return None
