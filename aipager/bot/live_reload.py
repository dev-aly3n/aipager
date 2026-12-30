"""What a live reload (SIGUSR1) reaches besides the config itself (roadmap
8.80).

``LifecycleMixin.reload_team`` swaps the bot's scopes and policy. Before
this module, nothing else followed:

- the message handlers' chat gate and the per-chat command menus were
  built once at start, so a scope added by a reload never received plain
  messages, and a removed one kept its menu;
- a removed or demoted member's held messages still drained, and their
  running turn kept the rights it started with.

Everything here runs only after a SUCCESSFUL scope reload, and only for
what the reload actually changed, so a reload of an unchanged file
changes nothing (the operator's one-DM install sees no difference).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from aipager import i18n
from aipager.i18n import Command, Msg, Plural
from aipager.state import (
    TURN_SENDER_MIXED, TURN_SENDER_TERMINAL, Status, TrackedSession,
)

if TYPE_CHECKING:  # pragma: no cover
    from aipager.policy import Policy
    from aipager.scope import Scope

log = logging.getLogger(__name__)

# The reply under a held message a reload dropped, as the chat reads it
# (plain words, no dashes): a single message is its own sentence, two or
# more go through a Plural.
_DROPPED_ONE = Msg("grp.dropped_one", "Dropped: {who} is no longer allowed to send here.",
                   note="Reply under a held message a config reload dropped; {who} is "
                        "@name", eg={"who": "@bob"})
_DROPPED = Plural("grp.dropped",
                  one="Dropped {n} message: {who} is no longer allowed to send here.",
                  other="Dropped {n} messages: {who} is no longer allowed to send here.",
                  note="As grp.dropped_one, for {n} held messages (2 or more)",
                  eg={"who": "@bob"})
_DROPPED_ANON_ONE = Msg("grp.dropped_anon_one",
                        "Dropped: this sender is no longer allowed to send here.",
                        note="As grp.dropped_one when the sender's name is unknown")
_DROPPED_ANON = Plural("grp.dropped_anon",
                       one="Dropped {n} message: this sender is no longer allowed to send "
                           "here.",
                       other="Dropped {n} messages: this sender is no longer allowed to "
                             "send here.",
                       note="As grp.dropped when the sender's name is unknown")
#: The same two replies in English, as ``str.format`` patterns.
DROPPED_REPLY = str(_DROPPED_ONE)
DROPPED_REPLY_MANY = _DROPPED.other


# ---- pure helpers -----------------------------------------------------------


def _scope_for(scopes, chat_id) -> Scope | None:
    for s in scopes or ():
        if s.chat_id == chat_id:
            return s
    return None


def _member_in(scope, user_id):
    if scope is None:
        return None
    for m in scope.members:
        if m.id == user_id:
            return m
    return None


def _is_user_id(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def can_prompt(scopes, policy, chat_id, user_id) -> bool:
    """Whether *user_id* may send a prompt in *chat_id* under *scopes* and
    *policy*: a member of that chat whose role has ``can_prompt``. The
    same rule as ``AuthMixin._can_prompt_user`` in scope mode."""
    member = _member_in(_scope_for(scopes, chat_id), user_id)
    if member is None:
        return False
    role = policy.get_role(member.role)
    return bool(role and role.can_prompt)


def sender_rules(scopes, policy, chat_id, user_id) -> list[dict]:
    """The rules a message of *user_id* in *chat_id* runs under, as notes
    for ``policy_snapshot.merge_snapshots``: the role, scope and member
    rules (``resolve_snapshot``), plus the floor when the sender may not
    prompt there (removed from the chat, or a role without
    ``can_prompt``). Pure."""
    from aipager.policy_snapshot import floor_snapshot, resolve_snapshot

    # The safety floor is the live one on both sides of a comparison
    # (roadmap 8.96): a reload that changes only policy.yaml's
    # ``safety:`` section takes no role's rights away, so it narrows no
    # running turn and drops no waiting note (an owner's included); the
    # new floor holds from the next message on.
    scope = _scope_for(scopes, chat_id)
    member = _member_in(scope, user_id)
    if member is None:
        return [floor_snapshot()]
    role = policy.get_role(member.role)
    # The members' root folder too, so a root the wizard moved (or a new
    # scope's root to keep off) narrows a running turn like any rule.
    from aipager.member_root import snapshot_bound
    rules = [resolve_snapshot(role, scope, member,
                              root_bound=snapshot_bound(role, scope, scopes))]
    if not (role and role.can_prompt):
        rules.append(floor_snapshot())
    return rules


def rules_narrowed(old_scopes, old_policy, new_scopes, new_policy,
                   chat_id, user_id) -> bool:
    """Whether the reload took something away from what *user_id*'s
    messages in *chat_id* may do: removed, demoted, new member or scope
    ``deny_tools``, or a ``policy.yaml`` edit to their role. Losing the
    right to prompt counts even when the rules read the same (a removed
    ``user`` falls to a floor that is as strict as their role). A change
    that only widens (a promotion) does not count: nothing in flight is
    ever touched for it. Pure."""
    from aipager.policy_snapshot import merge_snapshots, safety_rules

    if (can_prompt(old_scopes, old_policy, chat_id, user_id)
            and not can_prompt(new_scopes, new_policy, chat_id, user_id)):
        return True
    old = merge_snapshots(sender_rules(old_scopes, old_policy, chat_id,
                                       user_id))
    new = merge_snapshots(sender_rules(new_scopes, new_policy, chat_id,
                                       user_id))
    return safety_rules(merge_snapshots([old, new])) != safety_rules(old)


def _in_any(scopes, user_id) -> bool:
    return any(_member_in(s, user_id) is not None for s in scopes or ())


def narrowed_rules(old_scopes, old_policy, new_scopes, new_policy, chat_id,
                   user_id) -> list[dict] | None:
    """The rules *user_id*'s work in flight must now be held to, or
    ``None`` when the reload took nothing from them.

    With no known chat (an unstamped session aipager cannot place), only
    one thing is certain: someone who was in a scope and is in none now
    has no rights anywhere, so the floor."""
    from aipager.policy_snapshot import floor_snapshot

    if not chat_id:
        if _in_any(old_scopes, user_id) and not _in_any(new_scopes, user_id):
            return [floor_snapshot()]
        return None
    if rules_narrowed(old_scopes, old_policy, new_scopes, new_policy,
                      chat_id, user_id):
        return sender_rules(new_scopes, new_policy, chat_id, user_id)
    return None


def turn_authors(sess: TrackedSession) -> set[int] | None:
    """The Telegram users whose messages the running turn (and the
    messages Claude Code holds in its queue for the next one) run as, or
    ``None`` for a turn typed in the terminal (see :func:`_terminal_joiners`
    for one a Telegram message has joined).

    - one known sender (``turn_sender_id`` an int): that sender;
    - several (TURN_SENDER_MIXED): the authors the hook reported with it
      (``turn_mixed_authors``);
    - plus the author of every message Claude Code queued
      (``queued_targets``): such a message runs later with no hook of its
      own, under the snapshot the running turn leaves behind."""
    running = sess.turn_sender_id
    if running == TURN_SENDER_TERMINAL:
        return None
    authors: set[int] = set()
    if _is_user_id(running):
        authors.add(running)
    elif running == TURN_SENDER_MIXED:
        authors.update(a for a in sess.turn_mixed_authors if _is_user_id(a))
    authors |= _queued_authors(sess)
    return authors


def _queued_authors(sess) -> set[int]:
    out: set[int] = set()
    for target in sess.queued_targets:
        uid = target.get("driver_user_id") if isinstance(target, dict) else None
        if _is_user_id(uid):
            out.add(uid)
    return out


def _chat_members(scopes, chat_id) -> set[int]:
    scope = _scope_for(scopes, chat_id)
    return {m.id for m in scope.members} if scope is not None else set()


def _terminal_joiners(old_scopes, old_policy, chat_id) -> set[int]:
    """Who may have joined a terminal turn in *chat_id* under the old
    config (``session_ops._sender_differs_from``): a member of the
    session's chat whose role there has ``bypass_safety`` (an owner in
    that chat, roadmap 8.73: an owner of another chat is not one here), or
    the member of the session's own DM. A terminal turn a Telegram message
    joined is enforced with that message's rules (``joined_from_telegram``),
    so a joiner who was removed or demoted must not keep them."""
    out: set[int] = set()
    scope = _scope_for(old_scopes, chat_id)
    if scope is None:
        return out
    for m in scope.members:
        role = old_policy.get_role(m.role)
        if role is not None and getattr(role, "bypass_safety", False) is True:
            out.add(m.id)
        elif scope.kind == "dm":
            out.add(m.id)
    return out


def _who(old_scopes, new_scopes, chat_id, user_id) -> str:
    """``@label`` for a sender, from the chat as it was, else as it is,
    else any scope; a plain phrase when nobody knows them (for the log)."""
    shown = _who_shown(old_scopes, new_scopes, chat_id, user_id)
    return str(shown) if shown is not None else "this sender"


def _who_shown(old_scopes, new_scopes, chat_id, user_id) -> Command | None:
    """The sender as the reply names them (``@label``), or None when
    nobody knows them."""
    for scopes in (old_scopes, new_scopes):
        member = _member_in(_scope_for(scopes, chat_id), user_id)
        if member is not None:
            return Command(f"@{member.label}")
    for scopes in (old_scopes, new_scopes):
        for scope in scopes or ():
            member = _member_in(scope, user_id)
            if member is not None:
                return Command(f"@{member.label}")
    return None


def dropped_reply(tr, n: int, person: Command | None) -> str:
    """The reply under *n* dropped held messages of *person* (None: an
    unknown sender), in *tr*'s language."""
    if person is None:
        return tr.text(_DROPPED_ANON_ONE) if n == 1 else tr.n(_DROPPED_ANON, n, kind="text")
    if n == 1:
        return tr.text(_DROPPED_ONE, who=person)
    return tr.n(_DROPPED, n, kind="text", who=person)


# ---- the reload's reach -----------------------------------------------------


def refresh_chat_gate(gate, scopes) -> tuple[set[int], set[int]]:
    """Make the message handlers' chat gate (the ``filters.Chat`` built at
    start) admit exactly *scopes*' chats. Returns ``(added, removed)``."""
    wanted = {s.chat_id for s in scopes}
    current = set(gate.chat_ids)
    added = wanted - current
    removed = current - wanted
    if added:
        gate.add_chat_ids(sorted(added))
    if removed:
        gate.remove_chat_ids(sorted(removed))
    return added, removed


async def reach_work_in_flight(bot: Any, old_scopes: list[Scope],
                               old_policy: Policy) -> None:
    """Apply a successful scope reload to the work already under way.

    - A held message (``pending_queue``) whose sender may no longer prompt
      in its session's chat is dropped: 🤷 on it and one reply per sender
      in that chat.
    - A running turn whose author lost rights (:func:`rules_narrowed`) is
      narrowed: its snapshot becomes the strictest of itself and the
      author's new rules (the floor for one who may no longer prompt).
      Never wider. A terminal turn only when a Telegram message joined it.
    - That author's policy notes still waiting for the hook are deleted,
      so the hook cannot hand their old rules to the text Claude already
      has (it then runs at the floor, or joins the narrowed turn).

    Never raises past one session: a failure is logged and the next
    session is still reached.
    """
    from aipager.bot.transport import resolve_chat_id_int

    new_scopes, new_policy = bot.scopes, bot.policy
    for sess in list(bot.registry.all_sessions().values()):
        if sess.status is Status.GONE:
            continue
        try:
            chat_id = resolve_chat_id_int(sess)
            await _drop_held(bot, sess, chat_id, old_scopes, new_scopes,
                             new_policy)
            _narrow_turn(sess, chat_id, old_scopes, old_policy, new_scopes,
                         new_policy)
        except Exception:
            log.warning("[%s] live reload could not reach this session's "
                        "work in flight", sess.label, exc_info=True)
    # The scheduled prompts of sessions that have ended too: they come back
    # with a resume.
    try:
        from aipager.bot import schedule_rights
        schedule_rights.hold_schedules(new_scopes, new_policy,
                                       schedule_rights.chats_of(bot.registry))
    except Exception:
        log.warning("live reload could not reach the scheduled prompts", exc_info=True)
    _drop_receipts(bot, old_scopes, old_policy, new_scopes, new_policy)


def _drop_receipts(bot, old_scopes, old_policy, new_scopes, new_policy) -> None:
    """Messages sent to another session and not taken in yet (one can wait
    there for hours) carry the rights of the turn that sent them: when
    whoever drove that turn lost rights, their receipts go, and such a
    message runs restricted. One whose authors are not known (a turn
    another session's message started) goes when anyone lost any. Never
    raises."""
    from aipager.bot.transport import resolve_chat_id_int
    from aipager.peer_auth import drop_receipts_where

    def lost(chat_id, uid) -> bool:
        return bool(narrowed_rules(old_scopes, old_policy, new_scopes,
                                   new_policy, chat_id, uid))

    try:
        chats = {s.chat_id for s in old_scopes or ()}
        anyone = any(lost(c, u) for c in chats
                     for u in _chat_members(old_scopes, c))
        sessions = bot.registry.all_sessions()

        def stale(receipt) -> bool:
            if receipt.get("turn_origin") == "terminal":
                return False
            authors = receipt.get("authors")
            if not authors:
                return anyone
            sess = sessions.get(receipt.get("sender_session"))
            chat_id = resolve_chat_id_int(sess) if sess is not None else None
            where = [chat_id] if chat_id else chats
            return any(lost(c, u) for c in where for u in authors)

        n = drop_receipts_where(stale) if anyone else 0
        if n:
            log.info("Live reload dropped %d receipt(s) of messages between "
                     "sessions: who sent them lost rights", n)
    except Exception:
        log.warning("live reload could not check the messages between "
                    "sessions", exc_info=True)


async def _drop_held(bot, sess, chat_id, old_scopes, new_scopes,
                     new_policy) -> None:
    from aipager.bot import reactions
    from aipager.bot.transport import send_text

    if not chat_id:
        # No chat to judge the senders by: nothing is dropped on a guess
        # (the drain still re-resolves each sender when it sends).
        return
    kept: list = []
    dropped: dict[int, list] = {}
    for item in sess.pending_queue:
        uid = item[4] if len(item) > 4 else None
        if _is_user_id(uid) and not can_prompt(new_scopes, new_policy,
                                               chat_id, uid):
            dropped.setdefault(uid, []).append(item)
        else:
            kept.append(item)
    if not dropped:
        return
    # Taken out before anything is awaited, so a drain running meanwhile
    # can never send one of them.
    sess.pending_queue[:] = kept
    bot.registry.mark_dirty()
    for uid, items in dropped.items():
        who = _who(old_scopes, new_scopes, chat_id, uid)
        for item in items:
            log.info("[%s] Live reload dropped a held message from %s (%s "
                     "may no longer send in chat %s): %s", sess.label, uid,
                     who, chat_id, str(item[0])[:80])
        await bot._mark_not_delivered(sess, reactions.held_entries(items))
        if bot._app is None:
            continue
        # The chat's language, whoever was dropped.
        text = dropped_reply(i18n.for_chat(chat_id), len(items),
                             _who_shown(old_scopes, new_scopes, chat_id, uid))
        last_msg = items[-1][1]
        kwargs = {"chat_id": chat_id, "text": text}
        if last_msg:
            kwargs["reply_to_message_id"] = last_msg
        try:
            await send_text(bot._app.bot, **kwargs)
        except Exception:
            # The message may be gone; say it anyway, unthreaded.
            kwargs.pop("reply_to_message_id", None)
            try:
                await send_text(bot._app.bot, **kwargs)
            except Exception:
                log.debug("[%s] could not send the dropped-message reply",
                          sess.label, exc_info=True)


def _narrow_turn(sess, chat_id, old_scopes, old_policy, new_scopes,
                 new_policy) -> None:
    from aipager.policy_snapshot import (
        delete_notes, hold_linked_rules, list_outstanding_notes, narrow_own_rights,
        narrow_queued_prompts, narrow_snapshot, narrow_task_pins,
        narrow_triggers, note_driver_id, read_snapshot,
    )

    def _rules(uid):
        return narrowed_rules(old_scopes, old_policy, new_scopes, new_policy,
                              chat_id, uid)

    hold_linked_rules(sess.name)
    authors = turn_authors(sess)
    snap = read_snapshot(sess.name)
    snap = snap if isinstance(snap, dict) else {}
    joined = snap.get("joined_from_telegram") is True
    pure_terminal = snap.get("turn_origin") == "terminal" and not joined
    if authors is None:
        # A terminal turn is the operator's, and its snapshot is left
        # alone, unless a Telegram message joined it: the hook then
        # enforces that snapshot, which carries the joiner's rules.
        authors = (_terminal_joiners(old_scopes, old_policy, chat_id)
                   | _queued_authors(sess)) if joined else set()
    elif (sess.turn_sender_id is None and not pure_terminal
            and (sess.can_be_stopped() or sess.status is Status.UNKNOWN)):
        # Running, but whose turn it is is not known (it was already
        # running when the daemon restarted: ``turn_sender_id`` is never
        # persisted). Running includes waiting on a dialog and a job
        # whose background work goes on; a session loaded at start is
        # UNKNOWN until the monitor's first scan. Fail closed: anyone in
        # the chat, and any owner who may have joined, who lost rights
        # narrows it.
        authors |= _chat_members(old_scopes, chat_id) | _terminal_joiners(
            old_scopes, old_policy, chat_id)
    # Whoever the snapshot itself says its rights come from: a message that
    # ran from Claude Code's queue has a turn of its own rights.
    if (not pure_terminal
            and (sess.can_be_stopped() or sess.status is Status.UNKNOWN)):
        authors |= {d.get("user_id") for d in snap.get("drivers") or ()
                    if isinstance(d, dict) and _is_user_id(d.get("user_id"))}
    rules: list[dict] = []
    narrowed: list[int] = []
    for uid in sorted(authors):
        r = _rules(uid)
        if r is not None:
            rules += r
            narrowed.append(uid)
    if rules and narrow_snapshot(sess.name, rules):
        log.info("[%s] Live reload narrowed the running turn: %s lost "
                 "rights", sess.label, ", ".join(str(u) for u in narrowed))
    if narrow_queued_prompts(sess.name, _rules):
        log.info("[%s] Live reload: messages waiting in Claude's queue keep "
                 "the running turn's rules", sess.label)
    # Notes still waiting for the hook (text Claude already has): an
    # author who lost rights loses them, whatever the turn is. Deleted,
    # never rewritten: the hook may be consuming the same note right now,
    # and a rewrite could bring it back. Their text then matches no note:
    # joining a running turn it is held to the strictest of that turn
    # and the waiting notes (or the floor); starting a turn, to the
    # waiting notes' merge or the floor. That is never looser than the
    # author's new rules because a different sender's message is held
    # while another sender's note waits (the mixed-sender hold,
    # ``transport.mixed_sender_note_outstanding``, on every inbound path),
    # so the waiting notes are this author's own (deleted too) or carry
    # no sender (the floor). The queue drain does not consult that hold;
    # it runs at a turn end, when the hook has already taken the notes of
    # the turn's messages (it takes each one when Claude Code queues it).
    stale = [n for n in list_outstanding_notes(sess.name)
             if _is_user_id(note_driver_id(n))
             and _rules(note_driver_id(n)) is not None]
    if stale:
        delete_notes(sess.name, stale)
        log.info("[%s] Live reload deleted %d waiting policy note(s) of "
                 "%s", sess.label, len(stale), ", ".join(sorted(
                     {str(note_driver_id(n)) for n in stale})))
    # Prompts this session scheduled (a /loop, a cron) fire later with the
    # rights of the turn that scheduled them: never more than their author
    # may still have ("peer message authority").
    if narrow_triggers(sess.name, lambda uid, _recorded: None if uid is None else _rules(uid)):
        log.info("[%s] Live reload narrowed this session's scheduled "
                 "prompts", sess.label)
    # The rights a turn the session wakes itself for gets (a /goal
    # check-in, a timer): never more than whose prompt they came from may
    # still have.
    if narrow_own_rights(sess.name, _rules):
        log.info("[%s] Live reload narrowed this session's own rights",
                 sess.label)
    if narrow_task_pins(sess.name, _rules):
        log.info("[%s] Live reload narrowed this session's background tasks",
                 sess.label)
