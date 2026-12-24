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
turn, it waits and starts one of its own, and the hook fires then), and
``enforce`` reads the result (:func:`settled`) for every tool call of a turn
whose transcript shows it (``enforce._turn_notices``).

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
RESULT_PREFIX = "notice-"

#: How many of a session's turns are remembered. A request older than all
#: of them is unproven.
TURNS_MAX = 48
_TURNS_MAX_BYTES = 4 * 1024 * 1024
#: Claude's session records read to find a target by its name.
_RECORDS_MAX = 512
_RECORD_MAX_BYTES = 256 * 1024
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
    session, two of one name, no ``/proc``)."""
    m = _SOCKET_RE.match(to)
    pids = [int(m.group(1))] if m else _pids_named(_REF_RE.sub("", to))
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
        try:
            fd = os.open(_sessions_dir() / m.group(0), os.O_RDONLY
                         | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
            with os.fdopen(fd, "rb") as fh:
                rec = json.loads(fh.read(_RECORD_MAX_BYTES + 1))
        except (OSError, ValueError, RecursionError):
            continue
        if (isinstance(rec, dict) and rec.get("name") == name
                and os.path.exists(f"/proc/{pid}")):
            out.append(pid)
    return out


# ---- the watched session --------------------------------------------------------
#
# ``claude-policy-<session>.turns``, beside the session's snapshot and under
# the same protected name: when each prompt came, and, once its turn ended,
# the rights that turn had. ``{"rules": {key: rules}, "turns": [{"at", "end",
# "key"}]}``: *end* None while it runs, *key* None when its rights are not
# known. Written under the session's snapshot lock.

def _turns_path(session: str) -> Path:
    from aipager.policy_snapshot import snapshot_path
    return snapshot_path(session).with_suffix(".turns")


def _is_time(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _read_turns(session: str) -> tuple[list[dict], dict]:
    """``(turns, rules)``; both empty when there is no usable file."""
    try:
        fd = os.open(_turns_path(session), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as fh:
            if os.fstat(fh.fileno()).st_uid != os.getuid():
                return [], {}
            raw = json.loads(fh.read(_TURNS_MAX_BYTES + 1))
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
    path = _turns_path(session)
    tmp = path.with_suffix(f".turns.{os.getpid()}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                     | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"turns": turns, "rules": {
                k: v for k, v in rules.items() if k in used}}))
        os.replace(tmp, path)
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
            if not held:
                clear_turns(session)  # incomplete: nothing is proven by it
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


def note_turn_end(session: str, turn_rules: dict, earlier=None) -> None:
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
        key = hashlib.sha256(json.dumps(kept, sort_keys=True).encode()).hexdigest()[:16]
        rules[key] = kept
        if not ended:
            # A turn no prompt hook announced: a message out of the queue.
            ended = [{"at": now, "end": None, "key": None}]
            turns += ended
        for t in ended:
            t["end"], t["key"] = now, key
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

def _result_key(text: str) -> str:
    return RESULT_PREFIX + hashlib.sha256(
        text.encode("utf-8", "surrogatepass")).hexdigest()[:48]


def settle(session: str, text: str, transcript_path) -> None:
    """The notice *text* starts a turn of *session*: work out its rights and
    keep them for ``enforce``. Uses up the request it answers. Whatever
    fails leaves it unproven."""
    from aipager.policy_snapshot import drop_pin, write_pin
    key = _result_key(text)
    drop_pin(session, key)  # an earlier notice with this very text
    try:
        found = _rights_of(session, text, transcript_path)
        if found is not None:
            write_pin(session, key, {**found, "at": time.time()})
    except Exception:
        log.debug("could not settle a notice of %s", session, exc_info=True)
        drop_pin(session, key)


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
        told = _queued_at(transcript_path, text) or time.time()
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
            lines = fh.read().split(b"\n")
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


def settled(session: str, texts: list[str]) -> dict | None:
    """The rights of a turn the notices *texts* started (the strictest, if
    there are several), or None: unproven."""
    from aipager.policy_snapshot import _strictest_rules, _well_formed_rules, read_pin
    parts = []
    for text in texts:
        pin = read_pin(session, _result_key(text)) if session else None
        rules = pin.get("rules") if isinstance(pin, dict) else None
        if not _well_formed_rules(rules):
            return None
        parts.append(rules)
    return _strictest_rules(parts) if parts else None
