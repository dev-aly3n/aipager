"""The rights of prompts Claude scheduled, held to what their authors may do now.

A prompt a session scheduled (a cron, a /loop wakeup) runs later with the
rights of the turn that scheduled it (``policy_snapshot.write_trigger``),
for up to 30 days and across restarts. A live reload narrows the records of
whoever lost rights; this is for what a reload cannot see: the daemon was
down when the roles changed, or the session had ended. Run at the daemon's
start and after every reload, for every record there is.
"""

from __future__ import annotations

import logging
import time

from aipager import policy_snapshot as ps

log = logging.getLogger(__name__)

#: How long records stay that nothing can use any more. Claude Code ends a
#: recurring prompt after 30 days; one set for a single far date can wait
#: longer, as long as its session is known.
UNKNOWN_SESSION_SECONDS = 45 * 86400.0
KNOWN_SESSION_SECONDS = 400 * 86400.0

#: What makes rights wide or narrow, beside the lists of protected things
#: (which a new version of aipager may lengthen for everybody).
_WIDTH = ("bypass_safety", "confine_writes", "root", "allow_tools", "deny_tools")


def _strictest(rules: list[dict]) -> dict:
    return ps.safety_rules(ps.merge_snapshots(
        [{**r, "queued_at": float("-inf")} for r in rules]))


def _rules_from(scopes, policy, role_chat, session_chat, user_id) -> list[dict]:
    """The rules a message of *user_id* in the session of *session_chat*
    gets now, with the role they have in *role_chat*: as
    ``session_ops._inject_prompt`` resolves it. Not there, or a role that
    may not prompt: the floor."""
    from aipager.bot.live_reload import _member_in, _scope_for
    from aipager.member_root import snapshot_bound

    here = _scope_for(scopes, role_chat)
    member = _member_in(here, user_id)
    if member is None:
        return [ps.floor_snapshot()]
    role = policy.get_role(member.role)
    rules = [ps.resolve_snapshot(role, _scope_for(scopes, session_chat) or here, member,
                                 root_bound=snapshot_bound(role, here, scopes))]
    if not (role and role.can_prompt):
        rules.append(ps.floor_snapshot())
    return rules


def rules_now(scopes, policy, chat_id, user_id, record: dict) -> list[dict]:
    """What *user_id*'s part of *record* (a scheduled prompt of the session
    of *chat_id*) is held to now: their role in the chat it came from.
    Where that is not known (an older record): when one of their chats
    still gives what is recorded, that one, else the session's own chat.
    In no chat any more: the floor."""
    from aipager.bot.live_reload import _member_in

    known = [chat for uid, chat in record["chats"] if uid == user_id]
    if known:
        return [r for chat in known
                for r in _rules_from(scopes, policy, chat, chat_id, user_id)]
    chats = [s.chat_id for s in scopes or () if _member_in(s, user_id) is not None]
    if not chats:
        return [ps.floor_snapshot()]
    chats.sort(key=lambda c: c != chat_id)  # the session's own first
    recorded = ps.safety_rules(record["rules"])
    for chat in chats:
        now = _rules_from(scopes, policy, chat, chat_id, user_id)
        held = _strictest([recorded, *now])
        if all(held.get(k) == recorded.get(k) for k in _WIDTH):
            return now
    return _rules_from(scopes, policy, chats[0], chat_id, user_id)


def hold_schedules(scopes, policy, chat_of: dict[str, int | None]) -> int:
    """Every recorded prompt of every session (running, ended, unknown) to
    :func:`rules_now`. *chat_of*: the known sessions and their chats. How
    many were narrowed. Nothing to do in an install without roles."""
    if scopes is None:
        return 0
    n = 0
    for session in ps.scheduled_sessions():
        chat_id = chat_of.get(session)

        def held(uid, record, chat_id=chat_id):
            return rules_now(scopes, policy, chat_id, uid, record)
        n += ps.narrow_triggers(session, held)
    if n:
        log.info("%d scheduled prompt(s) are held to what their authors may do now", n)
    return n


def drop_unused(known, now: float | None = None) -> int:
    """Forget the records nothing can use any more."""
    now = time.time() if now is None else now
    n = 0
    for session, written in ps.scheduled_sessions().items():
        limit = KNOWN_SESSION_SECONDS if session in known else UNKNOWN_SESSION_SECONDS
        if now - written > limit:
            ps.clear_triggers(session)
            n += 1
    return n


def chats_of(registry) -> dict[str, int | None]:
    from aipager.bot.transport import resolve_chat_id_int
    out: dict[str, int | None] = {}
    for sess in registry.all_sessions().values():
        try:
            out[sess.name] = resolve_chat_id_int(sess)
        except Exception:  # noqa: BLE001 - its chat is not known
            out[sess.name] = None
    return out


def at_start(bot) -> None:
    """The daemon's start, before any hook of a session can need them in
    their new place and before a changed role could be missed. Never raises."""
    try:
        taken = ps.adopt_triggers()
        if taken:
            log.info("took over %d scheduled prompt(s) from the temp folder", taken)
        chats = chats_of(bot.registry)
        drop_unused(set(chats))
        hold_schedules(bot.scopes, bot.policy, chats)
    except Exception:
        log.warning("could not look after the scheduled prompts", exc_info=True)
