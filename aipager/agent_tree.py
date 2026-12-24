"""Which background agent started which, and what of the running agents a
restart keeps.

Pure functions over Claude Code's hook payloads and aipager's own state
file record: nothing here sends, renders, reads a file or reads a clock
(the clocks are passed in). Standard library only: ``state.py`` imports
this module, so it is in the ``aipager-hook`` import closure, which must
never load ``aipager.i18n`` (tests/test_i18n_hook_isolation.py).
"""

from __future__ import annotations

import bisect
import math
import re

#: The shape of a Claude Code agent id (and of a task id in a
#: ``<task-notification>``).
AGENT_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")

#: The tools Claude launches an agent with (``Task`` is the older name).
_AGENT_TOOLS = ("Agent", "Task")

# ── the task notification's still-running note (roadmap 8.41) ──────────────
#
# A <task-notification> for an agent carries a <note>; this wording
# (Claude Code 2.1.280) marks an agent that stopped while background work of
# its own still runs, and so will resume and notify again.
_TASK_NOTIFICATION_PREFIX = "<task-notification>"
_TASK_NOTIFICATION_SUFFIX = "</task-notification>"
_TASK_ID_RE = re.compile(r"<task-id>\s*([A-Za-z0-9_-]+)\s*</task-id>")
_STILL_RUNNING_NOTE = "background work of its own still running"
_RESULT_OPEN = "<result>"
_RESULT_CLOSE = "</result>"
_RESULT_TAG_RE = re.compile(r"<(/?)result>")


def still_running_task_ids(text: str) -> list[str]:
    """The task ids of the notifications in *text* whose agent stopped
    with background work still running. One text can carry several
    notifications (a background shell's, which has no note, then an
    agent's), so each is read on its own. Only a notification's own <note>
    counts: the agent's <result> after it is free text and may quote
    anything. See :func:`still_running_notes`."""
    return [task_id for task_id, _block in still_running_notes(text)]


class _Tags:
    """Where the result and closing tags of one text sit, found once, so
    that reading each notification is a lookup and the whole parse stays
    linear in the text (review rev-iter4-001: a big result mentioning the
    tags many times made the per-tag rescans quadratic).

    ``depth[k]`` is the result depth after the k-th result tag (``<result>``
    +1, ``</result>`` -1); ``low[k]`` the least of ``depth[0..k]``, and
    ``low_after[k]`` the least of ``depth[k..]``."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.pos: list[int] = []
        self.opens: list[bool] = []
        self.depth: list[int] = []
        self.low: list[int] = []
        depth = 0
        low = 0
        for match in _RESULT_TAG_RE.finditer(text):
            opens = not match.group(1)
            depth += 1 if opens else -1
            low = depth if not self.pos else min(low, depth)
            self.pos.append(match.start())
            self.opens.append(opens)
            self.depth.append(depth)
            self.low.append(low)
        self.low_after = self.depth[:]
        for k in range(len(self.low_after) - 2, -1, -1):
            self.low_after[k] = min(self.low_after[k], self.low_after[k + 1])
        self.closes = [m.start() for m in re.finditer(re.escape(_TASK_NOTIFICATION_SUFFIX), text)]

    def before(self, pos: int) -> int:
        """How many result tags start before *pos*."""
        return bisect.bisect_left(self.pos, pos)

    def last_result_tag(self, pos: int) -> str:
        """The last ``<result>`` or ``</result>`` before *pos* ("" if none)."""
        k = self.before(pos)
        if k == 0:
            return ""
        return _RESULT_OPEN if self.opens[k - 1] else _RESULT_CLOSE

    def top_level_at(self, pos: int) -> bool:
        """Whether the opening tag at *pos*, after some result, sits where a
        real notification of a batch does: straight after the previous
        one's closing tag, with every result before it paired and closed,
        and no result after it closing one opened before it."""
        text = self.text
        i = pos
        while i > 0 and text[i - 1].isspace():
            i -= 1
        if not text.endswith(_TASK_NOTIFICATION_SUFFIX, 0, i):
            return False
        k = self.before(pos)
        base = self.depth[k - 1] if k else 0
        if k and (base != 0 or self.low[k - 1] < 0):
            return False  # a result before it left open, or closed unopened
        return k == len(self.pos) or self.low_after[k] >= base

    def next_close(self, pos: int) -> int:
        """The first closing tag at or after *pos* (-1 if none)."""
        k = bisect.bisect_left(self.closes, pos)
        return self.closes[k] if k < len(self.closes) else -1

    def head_end(self, start: int, nxt: int) -> int:
        """Where the notification opening at *start* stops being Claude
        Code's own header (task id, status, summary, note): its first result
        tag, its closing tag or the next opening tag (*nxt*, -1 if none),
        whichever comes first."""
        ends = [i for i in (self.next_close(start), nxt) if i >= 0]
        k = self.before(start)
        if k < len(self.pos):
            ends.append(self.pos[k])
        return min(ends) if ends else len(self.text)


def _note(head: str) -> tuple[int, str] | None:
    """Where the first ``<note>...</note>`` of *head* starts, and its
    text: what a lazy ``<note>(.*?)</note>`` search finds (a ``<note>``
    with no ``</note>`` after it has none after any later one either),
    without the regex's rescan from every ``<note>``."""
    start = head.find("<note>")
    if start < 0:
        return None
    end = head.find("</note>", start + len("<note>"))
    if end < 0:
        return None
    return start, head[start + len("<note>"):end]


def still_running_notes(text: str) -> list[tuple[str, str]]:
    """``(task id, notification)`` for each agent in *text* whose LAST
    notification there says it stopped with background work of its own
    still running. A later notification of the same task id in the same
    text (Claude Code queues them in order: it resumed and stopped again
    meanwhile) is that agent's newer stop, so an earlier note says nothing
    any more. *notification* is the block from its opening to its closing
    tag, stripped: the same notification read again (its queue lines and
    its prompt) is the same text.

    Only top-level notifications count. A ``<result>`` is the agent's free
    text and may quote anything: whole notifications, several levels deep,
    unbalanced or unclosed (tester-iter3-001/002). Claude Code writes
    header, ``<note>``, then ``<result>``, then the closing tag, and joins
    a batch's notifications with a newline. Each opening tag is read by
    where it sits:

    * QUOTED: the last result tag before it is a ``<result>``. A real
      result ends only at a ``</result>`` and none came since, so it is
      inside a result for certain: it names no pause and supersedes
      nothing.
    * TRUSTED: no result tag before it at all. No quoted text can reach
      here: its own note counts.
    * Otherwise it MAY be quoted. It is taken as top-level when it sits as
      a batch's next notification does (:meth:`_Tags.top_level_at`):
      straight after a closing tag, every result before it paired, and no result
      after it closing more than it opens (an enclosing result's own
      ``</result>`` would). A result quoting a batch verbatim, or quoting
      a lone ``</result>``, fails that. Text crafted to read exactly as a
      batch (a lone ``</result>``, a closing tag, a block, then a lone
      ``<result>``) cannot be told from one; that one gap is accepted.
      A pause there that is not taken leaves the agent's earlier state
      alone (never a revival; a trusted pause stays, being the same read
      either way); any other notification of the agent there ends its
      pause (the safe side: the job only closes early, and the agent's
      late report keeps its launch rights).

    The accepted fail-safe losses, where a genuine pause that is not a
    batch's first block is not taken: an earlier report's or its own
    result holding a stray result tag or an unclosed quoted block, and a
    later report's lone ``</result>`` (it reads exactly as an enclosing
    quoted result's own close, so taking the pause there would let quoted
    text revive an agent).

    Only the header (before the block's first result tag, closing tag or
    next opening tag) names the task id and carries the note."""
    if not isinstance(text, str):
        return []
    last: dict[str, tuple[bool, str]] = {}
    start = text.find(_TASK_NOTIFICATION_PREFIX)
    tags = _Tags(text) if start >= 0 else None
    while start >= 0:
        here = start
        start = text.find(_TASK_NOTIFICATION_PREFIX, here + len(_TASK_NOTIFICATION_PREFIX))
        before = tags.last_result_tag(here)
        if before == _RESULT_OPEN:
            continue  # quoted inside a result
        head = text[here:tags.head_end(here, start)]
        note = _note(head)
        still = note is not None and _STILL_RUNNING_NOTE in note[1]
        match = _TASK_ID_RE.search(head, 0, note[0] if note is not None else len(head))
        if not match:
            continue
        task_id = match.group(1)
        if still and before and not tags.top_level_at(here):
            # May be quoted: never a pause. Only a pause is held back here;
            # any other notification of the agent ends its pause (the safe
            # side: the job only closes early).
            continue
        # To its first closing tag; with none before the next opening tag,
        # up to that one (the text a notification read alone gives too).
        limit = start if start >= 0 else len(text)
        end = tags.next_close(here)
        if end >= 0 and end + len(_TASK_NOTIFICATION_SUFFIX) > limit:
            end = -1
        block = (text[here:end + len(_TASK_NOTIFICATION_SUFFIX)] if end >= 0
                 else text[here:limit])
        last.pop(task_id, None)  # its newest notification, in text order
        last[task_id] = (still, block.strip())
    return [(task_id, block) for task_id, (still, block) in last.items() if still]


# ── the parent link ─────────────────────────────────────────────────────────

def _is_agent_id(value: object) -> bool:
    return isinstance(value, str) and AGENT_ID_RE.fullmatch(value) is not None


def launched_child(msg: object) -> str:
    """The id of the agent a ``PostToolUse`` payload says was launched
    from INSIDE another agent, or "".

    Claude Code 2.1.296: every hook fired inside a subagent carries that
    agent's ``agent_id``, and the ``Agent`` tool's ``tool_response`` is a
    dict whose ``agentId`` is the launched agent (``{isAsync, status:
    "async_launched", agentId, ...}``). Its ``status`` is not checked: a
    synchronous child has already stopped by then, so its link changes
    nothing. Anything else (the main loop's own call, another tool, a
    response that is not a dict, an id of the wrong shape, a self link)
    links nothing."""
    if not isinstance(msg, dict):
        return ""
    parent = msg.get("agent_id")
    if not _is_agent_id(parent):
        return ""
    if msg.get("tool_name") not in _AGENT_TOOLS:
        return ""
    response = msg.get("tool_response")
    if not isinstance(response, dict):
        return ""
    child = response.get("agentId")
    if not _is_agent_id(child) or child == parent:
        return ""
    return child


def async_launched(msg: object) -> str:
    """The id of the agent an ``Agent`` / ``Task`` ``PostToolUse`` says runs
    on asynchronously (``tool_response.isAsync`` true), or "": any caller,
    the main loop included (roadmap 8.120). An agent launched in the
    foreground and moved to the background mid-run reports it here."""
    if not isinstance(msg, dict) or msg.get("tool_name") not in _AGENT_TOOLS:
        return ""
    response = msg.get("tool_response")
    if not isinstance(response, dict) or response.get("isAsync") is not True:
        return ""
    child = response.get("agentId")
    return child if _is_agent_id(child) else ""


def launched(msg: object) -> str:
    """The id of the agent an ``Agent`` / ``Task`` ``PostToolUse`` launched,
    in the background or not, or "". One that ran in the foreground can be
    started again later by a message, and then reports back."""
    if not isinstance(msg, dict) or msg.get("tool_name") not in _AGENT_TOOLS:
        return ""
    response = msg.get("tool_response")
    child = response.get("agentId") if isinstance(response, dict) else None
    return child if _is_agent_id(child) else ""


# ── walking the links ───────────────────────────────────────────────────────

#: Joins two agent names where a row names the agent that started another
#: ("pipeline-runner › ship-tester"). Two names and a glyph, not a
#: sentence: never translated.
LINEAGE_SEP = " › "


def nearest_listed(parents: dict, agent_id: str, listed) -> str:
    """The first ancestor of *agent_id* (its parent, then that one's parent,
    and so on) that is in *listed*; "" when none is. *parents* maps a child
    to its parent. Ends on a cycle (an id seen twice)."""
    seen = {agent_id}
    current = parents.get(agent_id)
    while current and current not in seen:
        if current in listed:
            return current
        seen.add(current)
        current = parents.get(current)
    return ""


def top_ancestor(parents: dict, agent_id: str) -> str:
    """The last id on *agent_id*'s chain of parents (the agent at its top),
    or "" when it has no parent. Ends on a cycle (an id seen twice), with
    the last id before it repeated."""
    seen = {agent_id}
    top = ""
    current = parents.get(agent_id)
    while current and current not in seen:
        top = current
        seen.add(current)
        current = parents.get(current)
    return top


# ── the state file record ───────────────────────────────────────────────────

AGENTS_RECORD_VERSION = 1
#: How many entries each list of the record holds at most (the state's
#: ACTIVE_SUBAGENTS_CAP, passed in by the caller).
DEFAULT_RECORD_CAP = 100

# String caps, in characters.
_CAPS = {
    "label": 80, "type": 80, "desc": 200, "tool_arg": 200, "activity": 200,
    "prose": 300, "prose_msg": 100, "tool": 80,
}
_RUNNING_STRINGS = ("desc", "prose", "prose_msg", "tool", "tool_arg")


def _cap(key: str, value: str) -> str:
    return value[:_CAPS[key]]


def encode_agents(running: list[dict], job: list[dict], now_wall: float, *,
                  cap: int = DEFAULT_RECORD_CAP) -> dict | None:
    """The ``"agents"`` record the state file keeps for a session, or None
    when there is nothing to keep. Each entry already carries its
    ``started_wall``; strings are capped here and each list holds at most
    *cap* entries (the first ones)."""
    if not running and not job:
        return None
    out_running = []
    for entry in running[:cap]:
        out_running.append({
            "id": entry["id"],
            "label": _cap("label", entry.get("label") or ""),
            "started_wall": float(entry["started_wall"]),
            "waiting": bool(entry.get("waiting")),
            "parent": entry.get("parent") or "",
            **{k: _cap(k, entry.get(k) or "") for k in _RUNNING_STRINGS},
        })
    out_job = []
    for entry in job[:cap]:
        out_job.append({
            "id": entry["id"],
            "type": _cap("type", entry.get("type") or ""),
            "started_wall": float(entry["started_wall"]),
            "tool_count": int(entry.get("tool_count") or 0),
            "activity": _cap("activity", entry.get("activity") or ""),
        })
    return {"v": AGENTS_RECORD_VERSION, "saved_wall": float(now_wall),
            "running": out_running, "job": out_job}


def _wall(value: object, now_wall: float) -> float | None:
    """A usable wall-clock stamp: a finite number, not in the future."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    if not math.isfinite(value) or value <= 0.0 or value > now_wall:
        return None
    return value


def _place(started_wall: float, now_mono: float,
           now_wall: float) -> tuple[float, bool]:
    """This boot's monotonic stamp for a wall-clock start, and whether the
    clock had to restart from *now_mono* (the card's own guard,
    lifecycle._restore_card_clock): on a boot clock younger than the
    agent's age a stamp in the past would be negative."""
    elapsed = now_wall - started_wall
    if 0.0 <= elapsed < now_mono:
        return now_mono - elapsed, False
    return now_mono, True


def _strings(raw: dict, keys: tuple[str, ...]) -> dict | None:
    out = {}
    for key in keys:
        value = raw.get(key, "")
        if not isinstance(value, str):
            return None
        out[key] = _cap(key, value)
    return out


def _running_entry(raw: object, now_mono: float,
                   now_wall: float) -> dict | None:
    if not isinstance(raw, dict) or not _is_agent_id(raw.get("id")):
        return None
    label = raw.get("label")
    if not isinstance(label, str) or not label.strip():
        return None
    started_wall = _wall(raw.get("started_wall"), now_wall)
    if started_wall is None:
        return None
    waiting = raw.get("waiting", False)
    if not isinstance(waiting, bool):
        return None
    parent = raw.get("parent", "")
    if not isinstance(parent, str) or (
            parent and (not _is_agent_id(parent) or parent == raw["id"])):
        return None
    strings = _strings(raw, _RUNNING_STRINGS)
    if strings is None:
        return None
    started, restarted = _place(started_wall, now_mono, now_wall)
    return {"id": raw["id"], "label": _cap("label", label.strip()),
            "started": started, "clock_restarted": restarted,
            "waiting": waiting, "parent": parent, **strings}


def _job_entry(raw: object, now_mono: float, now_wall: float) -> dict | None:
    if not isinstance(raw, dict) or not _is_agent_id(raw.get("id")):
        return None
    agent_type = raw.get("type")
    if not isinstance(agent_type, str) or not agent_type.strip():
        return None
    started_wall = _wall(raw.get("started_wall"), now_wall)
    if started_wall is None:
        return None
    tool_count = raw.get("tool_count", 0)
    if (isinstance(tool_count, bool) or not isinstance(tool_count, int)
            or tool_count < 0):
        return None
    activity = raw.get("activity", "")
    if not isinstance(activity, str):
        return None
    started, restarted = _place(started_wall, now_mono, now_wall)
    return {"id": raw["id"], "type": _cap("type", agent_type.strip()),
            "started": started, "clock_restarted": restarted,
            "tool_count": tool_count,
            "activity": _cap("activity", activity)}


def _entries(raw: object, build, now_mono: float, now_wall: float,
             cap: int) -> list[dict] | None:
    if not isinstance(raw, list):
        return None
    out: list[dict] = []
    seen: set[str] = set()
    for item in raw:
        if len(out) >= cap:
            break
        entry = build(item, now_mono, now_wall)
        if entry is None or entry["id"] in seen:
            continue
        seen.add(entry["id"])
        out.append(entry)
    return out


def validate_agents(raw: object, now_mono: float, now_wall: float, *,
                    max_gap: float, cap: int = DEFAULT_RECORD_CAP,
                    ) -> dict | None:
    """The saved ``"agents"`` record, checked and placed on this boot's
    monotonic clock: ``{"running": [...], "job": [...]}``, each entry with
    a monotonic ``started`` and a ``clock_restarted`` flag. None when the
    record as a whole is unusable: not a dict, another version, lists of
    the wrong type, or a ``saved_wall`` that is not within the last
    *max_gap* seconds (agents that ended while the daemon was down that
    long would otherwise read as running). A bad entry is dropped on its
    own; a repeated id keeps its first entry. Never raises."""
    try:
        if not isinstance(raw, dict) or raw.get("v") != AGENTS_RECORD_VERSION:
            return None
        saved_wall = _wall(raw.get("saved_wall"), now_wall)
        if saved_wall is None or not now_wall - saved_wall < max_gap:
            return None
        running = _entries(raw.get("running", []), _running_entry,
                           now_mono, now_wall, cap)
        job = _entries(raw.get("job", []), _job_entry, now_mono, now_wall,
                       cap)
        if running is None or job is None:
            return None
        return {"running": running, "job": job}
    except Exception:  # noqa: BLE001 - a bad record never stops the start
        return None
