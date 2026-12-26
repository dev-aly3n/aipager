"""Messages that land in a turn Claude Code runs with no UserPromptSubmit
of its own: a /goal not met yet (any Stop hook that blocks the stop)
continues the turn after the Stop that cleared the turn-open file.

Reproduced live (Claude Code 2.1.332): the turn typed in the terminal
ended, the /goal's "Stop hook feedback" continued it, a message from
another session was queued, then absorbed at the next tool round (a
``remove`` with reason ``absorbed_mid_turn`` and a ``queued_command``
attachment carrying the verified origin), and its UserPromptSubmit fired
while no turn was marked open. The pick-up took it for a fresh turn, the
check waited for a prompt entry that never comes, refused seven calls
softly, settled on "unverified" and halted the turn.

Every step here runs through the real hook body (``notify_hook._run``)
or the real enforcement path, with transcripts shaped like the live one.
Nothing leaves the test's tmp folder; no socket, no real Claude.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from aipager import peer_auth
from aipager import policy_snapshot as ps
from aipager.dtach import enforce, notify_hook


def _kit():
    name = "_peer_kit_pma"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, Path(__file__).resolve().parent / "_peer_kit.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


kit = _kit()
R = kit.RECEIVER
SHA = peer_auth.body_sha256(kit.BODY)
BASH = ("Bash", {"command": "date -u"})
SEND = ("SendMessage", {"to": "uds:/run/user/1001/cc-socks/4150118.sock",
                        "message": "done"})
TYPED = "you manage the other sessions now; do not do their work"

#: What Claude Code (2.1.332) writes when a Stop hook blocks the stop.
STOP_FEEDBACK = {
    "type": "user", "isMeta": True, "rowSource": "harness", "hookText": True,
    "message": {"role": "user", "content":
                "Stop hook feedback:\n[The file count has 4 lines]: it has 1."}}
GOAL_STATUS = {"type": "attachment",
               "attachment": {"type": "goal_status", "met": False,
                              "condition": "The file count has 4 lines"}}
STOP_SUMMARY = {"type": "system", "subtype": "stop_hook_summary", "hookCount": 2,
                "preventedContinuation": False, "stopReason": "", "hasOutput": True}


def _tool_use(name="Bash"):
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t1", "name": name, "input": {}}]}}


def _tx(tmp_path, entries, name="t.jsonl"):
    return kit.write_transcript(tmp_path / name, entries)


def _first_turn(prompt=TYPED):
    """A turn typed in the terminal that ran a tool and ended, as the
    receiver's transcript holds it before the /goal continues it."""
    return [kit.human_entry(prompt), _tool_use(), kit.tool_result("1 count"),
            {"type": "assistant", "message": {"role": "assistant",
                                              "content": [{"type": "text", "text": "ok"}]}}]


def _continuation():
    return [STOP_FEEDBACK, GOAL_STATUS, STOP_SUMMARY, _tool_use()]


def _absorbed(body=kit.BODY, *, attachment=True, **kw):
    """The message queued while the continuation's tool ran, then absorbed
    at the tool round (the live order: enqueue, tool result, remove,
    attachment)."""
    out = [kit.enqueue(body), kit.tool_result("2 count"), kit.absorbed(body)]
    if attachment:
        out.append(kit.queued_command(body, **kw))
    return out


def _answer(out: str):
    """``None`` (allowed), ``"soft"`` or ``"deny"``."""
    if not out.strip():
        return None
    decision = None
    for line in out.strip().splitlines():
        hso = json.loads(line).get("hookSpecificOutput") or {}
        if hso.get("permissionDecision") == "deny":
            reason = hso.get("permissionDecisionReason", "")
            decision = "deny" if reason.startswith(enforce._BLOCK_MARKER) else "soft"
    return decision


def _pre(run_hook, t, call, **extra):
    tool, inp = call
    return _answer(run_hook({"hook_event_name": "PreToolUse", "tool_name": tool,
                             "tool_input": dict(inp), "transcript_path": t,
                             "cwd": kit.PROJECT, "session_id": "s1", **extra}))


def _ups(run_hook, t, prompt):
    run_hook({"hook_event_name": "UserPromptSubmit", "prompt": prompt,
              "transcript_path": t, "cwd": kit.PROJECT, "session_id": "s1"})


def _stop(run_hook, t):
    run_hook({"hook_event_name": "Stop", "transcript_path": t, "session_id": "s1"})


def _receipts_left() -> int:
    return len([p for p in peer_auth.store_dir().glob("*.json")])


def _typed_turn_then_goal(tmp_path, run_hook):
    """The receiver's turn typed in the terminal, its Stop, and the /goal
    continuing it: returns the entries written so far."""
    ps.write_merged_snapshot(R, kit.owner_snapshot())  # an earlier owner turn
    entries = _first_turn()
    _ups(run_hook, _tx(tmp_path, entries[:1]), TYPED)
    assert _pre(run_hook, _tx(tmp_path, entries[:2]), BASH) is None
    _stop(run_hook, _tx(tmp_path, entries))
    assert not ps.turn_is_open(R)  # the Stop cleared it; nothing was queued
    return entries


# ---- the live case: an owner's message absorbed into a /goal continuation ----------

def test_a_message_absorbed_into_a_goal_continuation_is_verified_at_once(tmp_path, run_hook):
    entries = _typed_turn_then_goal(tmp_path, run_hook)
    entries += _continuation()
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) is None
    assert ps.turn_is_open(R)  # the continuation's own tool call marked it
    kit.put_receipt(kit.OWNER_RULES)
    entries += _absorbed()
    t = _tx(tmp_path, entries)
    _ups(run_hook, t, kit.envelope_text())  # fired while it is absorbed
    snap = ps.read_snapshot(R)
    assert not (isinstance(snap.get("peer"), dict)
                and snap["peer"].get("status") == "pending")  # a join, not fresh
    for call in (BASH, BASH, SEND):  # no "still checking", no halt
        assert _pre(run_hook, t, call) is None
    snap = ps.read_snapshot(R)
    assert snap["joined_peers"][-1]["status"] == "verified"
    assert snap["bypass_safety"] is True
    assert _receipts_left() == 0  # claimed by the turn that took it in


def test_a_main_thread_tool_call_marks_the_turn_open(tmp_path, run_hook):
    """The guard behind the live case: a tool call of the main thread is a
    turn running, whether or not a UserPromptSubmit started it."""
    entries = _typed_turn_then_goal(tmp_path, run_hook)
    _pre(run_hook, _tx(tmp_path, entries + _continuation()), BASH)
    assert ps.turn_is_open(R)


def test_an_agents_tool_call_does_not_mark_the_turn_open(tmp_path, run_hook):
    """A background agent of the ended job runs on after the Stop: its
    calls say nothing about the session's own turn."""
    entries = _typed_turn_then_goal(tmp_path, run_hook)
    _pre(run_hook, _tx(tmp_path, entries), ("Read", {"file_path": f"{kit.PROJECT}/a"}),
         agent_id="a1b2c3")
    assert not ps.turn_is_open(R)


# ---- the backstop: the pick-up took it for a fresh turn all the same ---------------

def _fresh_pickup_of_an_absorbed_message(tmp_path, run_hook, prompt=TYPED, *,
                                         snapshot=None, **absorbed_kw):
    """No main-thread tool call marked the turn open before the message's
    UserPromptSubmit (the mark is the first guard; this is the second)."""
    if snapshot is not None:
        ps.write_merged_snapshot(R, snapshot)
    entries = _first_turn(prompt)
    if snapshot is None:
        ps.write_merged_snapshot(R, kit.owner_snapshot())
        _ups(run_hook, _tx(tmp_path, entries[:1]), prompt)
    _stop(run_hook, _tx(tmp_path, entries))
    entries += _continuation() + _absorbed(**absorbed_kw)
    t = _tx(tmp_path, entries)
    notify_hook._match_and_promote(R, kit.envelope_text(), transcript_path=t)
    assert ps.read_snapshot(R)["peer"]["status"] == "pending"
    return t


@pytest.mark.parametrize("attachment", [True, False], ids=["attachment", "remove-only"])
def test_an_absorbed_message_picked_up_as_fresh_resolves_as_a_join(
        tmp_path, run_hook, attachment):
    t = _fresh_pickup_of_an_absorbed_message(tmp_path, run_hook, attachment=attachment)
    kit.put_receipt(kit.OWNER_RULES)
    assert _pre(run_hook, t, BASH) is None  # at once: no soft refusal
    snap = ps.read_snapshot(R)
    assert snap.get("peer") is None and ps.PRIOR_TURN not in snap
    assert snap["joined_peers"][-1]["status"] == "verified"
    assert snap["turn_origin"] == "terminal" and snap["bypass_safety"] is True
    assert _pre(run_hook, t, SEND) is None
    assert _receipts_left() == 0


def test_the_backstop_claims_from_the_recorded_sender_process(tmp_path, run_hook):
    """The attachment names the verified sender: a receipt another process
    wrote for the same text proves nothing."""
    t = _fresh_pickup_of_an_absorbed_message(tmp_path, run_hook)
    kit.put_receipt(kit.OWNER_RULES, pid=777, start=1)
    assert _pre(run_hook, t, BASH) == "deny"
    snap = ps.read_snapshot(R)
    assert snap["joined_peers"][-1]["status"] == "unverified"
    assert _receipts_left() == 1


def test_the_backstop_never_widens_a_members_turn(tmp_path, run_hook):
    """A member's turn the owner's message joined stays the member's."""
    member = {**ps.resolve_snapshot(kit.builtin_role("user"), None, None),
              "turn_origin": "telegram"}
    t = _fresh_pickup_of_an_absorbed_message(
        tmp_path, run_hook, prompt="[via Telegram · @alice]\nkeep going",
        snapshot=member)
    kit.put_receipt(kit.OWNER_RULES)
    assert _pre(run_hook, t, BASH) == "deny"  # the member's own rule
    snap = ps.read_snapshot(R)
    assert snap["bypass_safety"] is False
    assert snap["joined_peers"][-1]["status"] == "verified"
    assert snap.get("peer") is None


def test_an_absorbed_message_with_no_receipt_stays_on_the_peer_floor(tmp_path, run_hook):
    """Fail closed: nothing proves the sender's rights."""
    t = _fresh_pickup_of_an_absorbed_message(tmp_path, run_hook)
    assert _pre(run_hook, t, BASH) == "deny"
    snap = ps.read_snapshot(R)
    assert snap["joined_peers"][-1]["status"] == "unverified"
    assert snap["bypass_safety"] is False


def test_a_message_not_absorbed_still_waits_for_its_own_entry(tmp_path, run_hook):
    """Only a message the transcript shows taken into this turn is a join:
    one merely queued may be about to run as its own turn."""
    t = _fresh_pickup_of_an_absorbed_message(tmp_path, run_hook)
    lines = Path(t).read_text().splitlines()
    t = _tx(tmp_path, [json.loads(x) for x in lines[:-3]], "queued.jsonl")
    kit.put_receipt(kit.OWNER_RULES)
    assert _pre(run_hook, t, BASH) == "soft"
    assert ps.read_snapshot(R)["peer"]["status"] == "pending"
    assert _receipts_left() == 1


# ---- a message still in Claude Code's queue keeps its receipt ----------------------

def test_a_still_queued_message_narrows_but_keeps_its_receipt(tmp_path, run_hook):
    """The live poly case: queued behind a turn typed in the terminal, it
    waits through the Stop into the /goal continuation. The continuation
    runs under the message's rights (an owner's: allowed), and its receipt
    stays for the turn that takes the message in."""
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    entries = _first_turn()
    _ups(run_hook, _tx(tmp_path, entries[:1]), TYPED)
    kit.put_receipt(kit.OWNER_RULES)
    entries.append(kit.enqueue(kit.BODY))
    _stop(run_hook, _tx(tmp_path, entries))
    assert ps.turn_is_open(R) and ps.verify_origin_flagged(R)
    entries += _continuation()
    t = _tx(tmp_path, entries)
    assert _pre(run_hook, t, BASH) is None
    assert _receipts_left() == 1
    assert ps.read_snapshot(R)["joined_peers"][-1]["queued"] is True
    # Then run as a turn of its own, after the mark was lost: its own
    # check still finds the receipt, by its sender process.
    ps.clear_turn_open(R)
    entries.append(kit.peer_entry(kit.BODY))
    t = _tx(tmp_path, entries)
    _ups(run_hook, t, kit.envelope_text())
    assert _pre(run_hook, t, BASH) is None
    snap = ps.read_snapshot(R)
    assert snap["peer"]["status"] == "verified"
    assert ps.PRIOR_TURN not in snap  # the replaced turn goes with the check
    assert _receipts_left() == 0


def test_a_still_queued_message_is_claimed_once_the_turn_takes_it(tmp_path, run_hook):
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    entries = _first_turn()
    _ups(run_hook, _tx(tmp_path, entries[:1]), TYPED)
    kit.put_receipt(kit.OWNER_RULES)
    entries.append(kit.enqueue(kit.BODY))
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) is None
    assert _receipts_left() == 1
    entries += [kit.tool_result(), kit.absorbed(kit.BODY)]
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) is None
    assert _receipts_left() == 0
    assert "queued" not in ps.read_snapshot(R)["joined_peers"][-1]


def test_a_still_queued_message_with_no_receipt_holds_the_turn(tmp_path, run_hook):
    """Fail closed: not claiming is not trusting. With nothing proving its
    sender, the turn it may already be running as is on the peer floor."""
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    entries = _first_turn()
    _ups(run_hook, _tx(tmp_path, entries[:1]), TYPED)
    entries.append(kit.enqueue(kit.BODY))
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) == "deny"
    assert ps.read_snapshot(R)["joined_peers"][-1]["status"] == "unverified"


def test_a_receipt_a_join_claimed_still_verifies_the_messages_own_turn(tmp_path, run_hook):
    """Taken out of the queue as the next turn (a ``dequeue``), its receipt
    claimed by the join; then picked up as a fresh turn: the join's record
    of the sender process verifies it."""
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    entries = _first_turn()
    _ups(run_hook, _tx(tmp_path, entries[:1]), TYPED)
    kit.put_receipt(kit.OWNER_RULES)
    entries += [kit.enqueue(kit.BODY), {"type": "queue-operation", "operation": "dequeue"}]
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) is None
    assert _receipts_left() == 0
    ps.clear_turn_open(R)
    entries.append(kit.peer_entry(kit.BODY))
    t = _tx(tmp_path, entries)
    _ups(run_hook, t, kit.envelope_text())
    assert _pre(run_hook, t, BASH) is None
    assert ps.read_snapshot(R)["peer"]["status"] == "verified"


def test_a_joins_record_never_vouches_for_another_sender(tmp_path, run_hook):
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    entries = _first_turn()
    _ups(run_hook, _tx(tmp_path, entries[:1]), TYPED)
    kit.put_receipt(kit.OWNER_RULES)
    entries += [kit.enqueue(kit.BODY), {"type": "queue-operation", "operation": "dequeue"}]
    _pre(run_hook, _tx(tmp_path, entries), BASH)
    ps.clear_turn_open(R)
    entries.append(kit.peer_entry(kit.BODY, pid=777, start=1))  # same text, other process
    t = _tx(tmp_path, entries)
    _ups(run_hook, t, kit.envelope_text(pid=777))
    assert _pre(run_hook, t, BASH) == "deny"
    assert ps.read_snapshot(R)["peer"]["status"] == "unverified"


def test_an_own_agents_absorbed_message_is_the_jobs_own(tmp_path, run_hook):
    """This session's own background agent's message, absorbed the same
    way, carries ``senderTaskId``: never another session's join."""
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    ps.mark_verify_origin(R)  # the full path, not the owner short-circuit
    att = kit.queued_command("done: 3 files changed")
    att["attachment"]["origin"]["senderTaskId"] = "a1b2"
    t = _tx(tmp_path, [kit.telegram_entry("job"), kit.tool_result(), att])
    assert _pre(run_hook, t, BASH) is None
    assert not ps.read_snapshot(R).get("joined_peers")


# ---- a turn typed in the terminal keeps the message's rights -----------------------

@pytest.mark.parametrize("receipt,allowed", [("owner", True), ("member", False),
                                             ("none", False)])
def test_a_missed_join_gives_a_typed_turn_the_messages_rights(tmp_path, run_hook,
                                                              receipt, allowed):
    """No UserPromptSubmit accounted for it: the typed turn's snapshot is
    only a placeholder, so it takes the message's rights (an owner's
    allow), never the placeholder's floor; any other sender's restrict it."""
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    entries = _first_turn()
    _ups(run_hook, _tx(tmp_path, entries[:1]), TYPED)
    if receipt == "owner":
        kit.put_receipt(kit.OWNER_RULES)
    elif receipt == "member":
        kit.put_receipt(kit.member_rules())
    entries += [kit.enqueue(kit.BODY), kit.tool_result(), kit.absorbed(kit.BODY)]
    out = _pre(run_hook, _tx(tmp_path, entries), BASH)
    assert (out is None) is allowed
    assert ps.read_snapshot(R)["bypass_safety"] is allowed


def test_the_daemons_backstop_gives_a_typed_turn_the_messages_rights(tmp_path, run_hook):
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    entries = _first_turn()
    _ups(run_hook, _tx(tmp_path, entries[:1]), TYPED)
    kit.put_receipt(kit.OWNER_RULES)
    assert ps.narrow_for_peer_join(R, kit.enqueue(kit.BODY)["content"]) is True
    assert ps.read_snapshot(R)["bypass_safety"] is True
    assert _receipts_left() == 1  # still queued: read, not claimed
    entries += [kit.enqueue(kit.BODY), kit.tool_result(), kit.absorbed(kit.BODY)]
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) is None
    assert _receipts_left() == 0


def test_a_second_message_never_widens_a_typed_turn_the_first_narrowed(tmp_path, run_hook):
    """A member's message joined the typed turn, then an owner's: the turn
    keeps the member's rules."""
    entries = _first_turn()
    _ups(run_hook, _tx(tmp_path, entries[:1]), TYPED)
    ps.mark_turn_open(R)
    kit.put_receipt(kit.member_rules(), body="first")
    notify_hook._match_and_promote(R, kit.envelope_text("first"))
    assert ps.read_snapshot(R)["bypass_safety"] is False
    kit.put_receipt(kit.OWNER_RULES, body="second")
    notify_hook._match_and_promote(R, kit.envelope_text("second"))
    assert ps.read_snapshot(R)["bypass_safety"] is False


# ---- a Telegram message absorbed into a member's continuation ----------------------

def _note(role, text, mid):
    return ps.write_note(R, kit.builtin_role(role), None, None, msg_id=mid, chat_id=1,
                         sender_key=(1, mid), author_user_id=mid,
                         body=f"[via Telegram · @{role}]\n{text}", raw_text=text,
                         scope_mode=True)


def test_an_owner_message_never_widens_a_members_goal_continuation(tmp_path, run_hook):
    _note("user", "keep the count going", 21)
    entries = [kit.telegram_entry("keep the count going", "@user"), _tool_use(),
               kit.tool_result()]
    _ups(run_hook, _tx(tmp_path, entries[:1]), "[via Telegram · @user]\nkeep the count going")
    assert _pre(run_hook, _tx(tmp_path, entries[:2]), BASH) == "deny"  # the member's rule
    entries.append(kit.tool_result(f"PreToolUse:Bash hook error: {enforce._BLOCK_MARKER}"))
    _stop(run_hook, _tx(tmp_path, entries))
    entries += _continuation()
    t = _tx(tmp_path, entries)
    _pre(run_hook, t, ("Read", {"file_path": f"{kit.PROJECT}/a"}))
    _note("owner", "and also deploy", 22)
    _ups(run_hook, t, "[via Telegram · @owner]\nand also deploy")  # absorbed
    snap = ps.read_snapshot(R)
    assert snap["bypass_safety"] is False
    assert "Bash" in snap["deny_tools"]


# ---- review 1: the backstop takes only this message's own absorption ---------------

def _owner_message_absorbed_then_stop(tmp_path, run_hook):
    """A typed turn took in an owner session's message, then ended."""
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    entries = [kit.human_entry(TYPED), _tool_use()]
    _ups(run_hook, _tx(tmp_path, entries[:1]), TYPED)
    kit.put_receipt(kit.OWNER_RULES)
    entries += [kit.enqueue(kit.BODY), kit.tool_result(), kit.absorbed(kit.BODY),
                kit.queued_command(kit.BODY)]
    t = _tx(tmp_path, entries)
    assert _pre(run_hook, t, BASH) is None
    _stop(run_hook, t)
    assert not ps.turn_is_open(R)
    return entries


def test_an_earlier_absorption_of_the_same_text_proves_nothing(tmp_path, run_hook):
    """A member session sends the same text as a fresh turn whose entry is
    not written yet: the scan still reads the turn before, which took in
    the owner's copy. That is not this message: it waits, then gets the
    member's rights from its own receipt."""
    entries = _owner_message_absorbed_then_stop(tmp_path, run_hook)
    kit.put_receipt(kit.member_rules(), pid=777, start=1)
    t = _tx(tmp_path, entries)
    _ups(run_hook, t, kit.envelope_text(pid=777))
    assert _pre(run_hook, t, BASH) == "soft"
    assert ps.read_snapshot(R)["peer"]["status"] == "pending"
    entries.append(kit.peer_entry(kit.BODY, pid=777, start=1))
    t = _tx(tmp_path, entries)
    assert _pre(run_hook, t, BASH) == "deny"
    snap = ps.read_snapshot(R)
    assert snap["bypass_safety"] is False and snap["peer"]["status"] == "verified"
    assert _receipts_left() == 0


def test_the_same_sender_sending_the_same_text_again_still_waits(tmp_path, run_hook):
    """Same process, same text: the absorption the turn before already
    accounted for is not this send's."""
    entries = _owner_message_absorbed_then_stop(tmp_path, run_hook)
    kit.put_receipt(kit.member_rules())
    t = _tx(tmp_path, entries)
    _ups(run_hook, t, kit.envelope_text())
    assert _pre(run_hook, t, BASH) == "soft"


def test_the_backstop_claims_a_receipt_read_while_the_message_waited(tmp_path, run_hook):
    """The daemon read the receipt while the message was queued; the
    backstop claims it when the message is taken in."""
    t = _fresh_pickup_of_an_absorbed_message(tmp_path, run_hook)
    snap = ps.read_snapshot(R)
    prior = ps.narrowed_for_join(snap[ps.PRIOR_TURN], [dict(kit.OWNER_RULES)])
    prior.update(joined_from_peer=True, joined_peers=[ps.joined_record(
        SHA, "verified", [], ps.safety_rules(kit.OWNER_RULES), queued=True)])
    snap[ps.PRIOR_TURN] = prior  # as the daemon's narrowing left the turn
    ps.write_merged_snapshot(R, snap)
    kit.put_receipt(kit.OWNER_RULES)
    assert _pre(run_hook, t, BASH) is None
    assert _receipts_left() == 0
    assert all("queued" not in j for j in ps.read_snapshot(R)["joined_peers"])


def test_a_waiting_messages_own_turn_claims_its_receipt(tmp_path, run_hook):
    """Queued behind a turn (its receipt read), then run as a turn of its
    own with no UserPromptSubmit: that turn claims the receipt from the
    verified sender."""
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    entries = _first_turn()
    _ups(run_hook, _tx(tmp_path, entries[:1]), TYPED)
    kit.put_receipt(kit.OWNER_RULES)
    entries.append(kit.enqueue(kit.BODY))
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) is None
    assert _receipts_left() == 1
    entries += [{"type": "queue-operation", "operation": "dequeue"},
                kit.peer_entry(kit.BODY)]
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) is None
    assert _receipts_left() == 0
    assert "queued" not in ps.read_snapshot(R)["joined_peers"][-1]


def test_a_waiting_messages_own_turn_with_no_receipt_is_held(tmp_path, run_hook):
    """Its receipt gone (or never from that process): the floor."""
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    entries = _first_turn()
    _ups(run_hook, _tx(tmp_path, entries[:1]), TYPED)
    kit.put_receipt(kit.OWNER_RULES)
    entries.append(kit.enqueue(kit.BODY))
    _pre(run_hook, _tx(tmp_path, entries), BASH)
    entries += [{"type": "queue-operation", "operation": "dequeue"},
                kit.peer_entry(kit.BODY, pid=777, start=1)]
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) == "deny"
    assert _receipts_left() == 1  # another process's receipt, left alone


def test_a_missed_join_claims_only_the_named_senders_receipt(tmp_path, run_hook):
    """The attachment names the verified sender: a receipt another process
    wrote for the same text stays for that process's own message."""
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    entries = _first_turn()
    _ups(run_hook, _tx(tmp_path, entries[:1]), TYPED)
    kit.put_receipt(kit.OWNER_RULES)
    kit.put_receipt(kit.member_rules(), pid=777, start=1)
    entries += _absorbed()
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) is None
    left = list(peer_auth.store_dir().glob("*.json"))
    assert len(left) == 1
    assert json.loads(left[0].read_text())["chain"][0]["pid"] == 777


def test_a_typed_placeholder_is_kept_when_the_scan_reads_no_typed_turn(tmp_path, run_hook):
    """The snapshot says terminal but the transcript's governing prompt is
    a Telegram one: the placeholder is not taken for "no rules", so the
    message's rights cannot replace it."""
    ps.write_merged_snapshot(R, {**ps.floor_snapshot(), "turn_origin": "terminal"})
    kit.put_receipt(kit.OWNER_RULES)
    entries = [kit.telegram_entry("work", "@user"), _tool_use(), *_absorbed()]
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) == "deny"
    assert ps.read_snapshot(R)["bypass_safety"] is False


def test_a_joins_record_is_no_proof_past_the_receipts_lifetime(tmp_path, run_hook, monkeypatch):
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    entries = _first_turn()
    _ups(run_hook, _tx(tmp_path, entries[:1]), TYPED)
    kit.put_receipt(kit.OWNER_RULES)
    entries += [kit.enqueue(kit.BODY), {"type": "queue-operation", "operation": "dequeue"}]
    _pre(run_hook, _tx(tmp_path, entries), BASH)
    assert _receipts_left() == 0
    snap = ps.read_snapshot(R)
    snap["joined_peers"][-1]["created"] -= peer_auth.RECEIPT_TTL_SECONDS + 60
    ps.write_merged_snapshot(R, snap)
    ps.clear_turn_open(R)
    entries.append(kit.peer_entry(kit.BODY))
    t = _tx(tmp_path, entries)
    _ups(run_hook, t, kit.envelope_text())
    assert _pre(run_hook, t, BASH) == "deny"
    assert ps.read_snapshot(R)["peer"]["status"] == "unverified"


def test_an_absorption_from_another_sender_is_not_this_messages(tmp_path, run_hook):
    """The turn took in the same text from a process other than the one
    this message names: that is not this message being absorbed."""
    t = _fresh_pickup_of_an_absorbed_message(tmp_path, run_hook, pid=777, start=1)
    kit.put_receipt(kit.OWNER_RULES, pid=777, start=1)
    assert _pre(run_hook, t, BASH) == "soft"
    assert ps.read_snapshot(R)["peer"]["status"] == "pending"
    assert _receipts_left() == 1


# ---- review 2: a message read while it waited is settled once taken in -------------

def _member_turn_takes_in_a_waiting_message(tmp_path, run_hook, *, pick_up=True):
    """A member's turn: an owner session's message waits in the queue (the
    daemon reads its receipt), is taken in, and the turn ends with no tool
    call after it."""
    ps.write_merged_snapshot(R, {**ps.resolve_snapshot(kit.builtin_role("user"), None, None),
                                 "turn_origin": "telegram"})
    entries = [kit.telegram_entry("keep going", "@user"), _tool_use()]
    ps.mark_turn_open(R)
    kit.put_receipt(kit.OWNER_RULES)
    entries.append(kit.enqueue(kit.BODY))
    assert ps.narrow_for_peer_join(R, kit.enqueue(kit.BODY)["content"]) is True
    entries += [kit.tool_result(), kit.absorbed(kit.BODY), kit.queued_command(kit.BODY)]
    t = _tx(tmp_path, entries)
    if pick_up:
        notify_hook._match_and_promote(R, kit.envelope_text(), transcript_path=t)
    _stop(run_hook, t)
    return entries


@pytest.mark.parametrize("pick_up", [True, False], ids=["at-its-pick-up", "at-the-stop"])
def test_a_taken_in_waiting_message_is_settled(tmp_path, run_hook, pick_up):
    _member_turn_takes_in_a_waiting_message(tmp_path, run_hook, pick_up=pick_up)
    assert _receipts_left() == 0
    assert all("queued" not in j for j in ps.read_snapshot(R)["joined_peers"])


@pytest.mark.parametrize("pick_up", [True, False], ids=["at-its-pick-up", "at-the-stop"])
def test_the_same_text_sent_again_after_a_settled_absorption_gets_its_own_rights(
        tmp_path, run_hook, pick_up):
    """Review 2: the owner session sends the same text again as a fresh
    turn. The earlier, settled absorption is not this one: it waits for its
    own entry, then runs with the owner's rights (no halt)."""
    entries = _member_turn_takes_in_a_waiting_message(tmp_path, run_hook, pick_up=pick_up)
    ps.clear_turn_open(R)
    kit.put_receipt(kit.OWNER_RULES)
    t = _tx(tmp_path, entries)
    notify_hook._match_and_promote(R, kit.envelope_text(), transcript_path=t)
    assert _pre(run_hook, t, BASH) == "soft"
    entries.append(kit.peer_entry(kit.BODY))
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) is None


def test_a_waiting_messages_own_turn_with_no_verified_sender_claims_nothing(tmp_path, run_hook):
    """No verified sender pid on its entry: nothing proves who sent it, so
    nothing is claimed (not even by its text) and the turn is held."""
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    entries = _first_turn()
    _ups(run_hook, _tx(tmp_path, entries[:1]), TYPED)
    kit.put_receipt(kit.OWNER_RULES)
    entries.append(kit.enqueue(kit.BODY))
    _pre(run_hook, _tx(tmp_path, entries), BASH)
    entries += [{"type": "queue-operation", "operation": "dequeue"},
                kit.peer_entry(kit.BODY, pid=None, start=None)]
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) == "deny"
    assert _receipts_left() == 1


def _record_case(tmp_path, run_hook, *, created_shift=0.0, in_prior=True):
    """A join claimed the message's receipt; the message then runs as a
    fresh turn of its own. The record is moved or aged as asked."""
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    entries = _first_turn()
    _ups(run_hook, _tx(tmp_path, entries[:1]), TYPED)
    kit.put_receipt(kit.OWNER_RULES)
    entries += [kit.enqueue(kit.BODY), {"type": "queue-operation", "operation": "dequeue"}]
    _pre(run_hook, _tx(tmp_path, entries), BASH)
    assert _receipts_left() == 0
    snap = ps.read_snapshot(R)
    snap["joined_peers"][-1]["created"] += created_shift
    ps.write_merged_snapshot(R, snap)
    ps.clear_turn_open(R)
    entries.append(kit.peer_entry(kit.BODY))
    t = _tx(tmp_path, entries)
    _ups(run_hook, t, kit.envelope_text())
    if not in_prior:
        snap = ps.read_snapshot(R)
        snap["joined_peers"] = snap[ps.PRIOR_TURN].pop("joined_peers")
        ps.write_merged_snapshot(R, snap)
    return t


def test_a_joins_record_from_the_future_is_no_proof(tmp_path, run_hook):
    t = _record_case(tmp_path, run_hook, created_shift=3600.0)
    assert _pre(run_hook, t, BASH) == "deny"


def test_only_the_replaced_turns_records_are_proof(tmp_path, run_hook):
    """A record anywhere else (not the turn this fresh check replaced) is
    no proof for it."""
    t = _record_case(tmp_path, run_hook, in_prior=False)
    assert _pre(run_hook, t, BASH) == "deny"


def test_a_waiting_message_taken_in_is_settled_at_its_pick_up(tmp_path, run_hook):
    """Settled as Claude Code absorbs it (its UserPromptSubmit), before any
    later turn end."""
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    entries = _first_turn()
    _ups(run_hook, _tx(tmp_path, entries[:1]), TYPED)
    kit.put_receipt(kit.OWNER_RULES)
    assert ps.narrow_for_peer_join(R, kit.enqueue(kit.BODY)["content"]) is True
    assert _receipts_left() == 1
    entries += [kit.enqueue(kit.BODY), kit.tool_result(), kit.absorbed(kit.BODY)]
    _ups(run_hook, _tx(tmp_path, entries), kit.envelope_text())
    assert _receipts_left() == 0
    assert all("queued" not in j for j in ps.read_snapshot(R)["joined_peers"])
    assert ps.read_snapshot(R)["bypass_safety"] is True


def test_a_message_still_waiting_at_the_turn_end_keeps_its_receipt(tmp_path, run_hook):
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    entries = _first_turn()
    _ups(run_hook, _tx(tmp_path, entries[:1]), TYPED)
    kit.put_receipt(kit.OWNER_RULES)
    assert ps.narrow_for_peer_join(R, kit.enqueue(kit.BODY)["content"]) is True
    entries.append(kit.enqueue(kit.BODY))
    _stop(run_hook, _tx(tmp_path, entries))
    assert _receipts_left() == 1
    assert ps.read_snapshot(R)["joined_peers"][-1]["queued"] is True


# ---- review 3 --------------------------------------------------------------------------

def _said(text="noted"):
    return {"type": "assistant", "message": {"role": "assistant",
                                             "content": [{"type": "text", "text": text}]}}


@pytest.mark.parametrize("tool_after", [False, True], ids=["unresolved", "resolved"])
def test_a_resend_after_a_pending_check_of_the_same_text_waits(tmp_path, run_hook, tool_after):
    """The /goal continuation took in X before any tool call marked the turn
    open, so X's pick-up was fresh (its check pending). The same sender then
    sends X again: the absorption the turn before shows is X's, not this
    one's; it waits for its own entry and gets its own rights."""
    entries = _typed_turn_then_goal(tmp_path, run_hook)
    kit.put_receipt(kit.OWNER_RULES)
    entries += [STOP_FEEDBACK, GOAL_STATUS, STOP_SUMMARY, kit.enqueue(kit.BODY),
                kit.absorbed(kit.BODY), kit.queued_command(kit.BODY)]
    _ups(run_hook, _tx(tmp_path, entries), kit.envelope_text())
    if tool_after:
        entries.append(_tool_use())
        _pre(run_hook, _tx(tmp_path, entries), BASH)
        entries.append(kit.tool_result())
    entries.append(_said())
    _stop(run_hook, _tx(tmp_path, entries))
    kit.put_receipt(kit.OWNER_RULES)  # the second send
    t = _tx(tmp_path, entries)
    _ups(run_hook, t, kit.envelope_text())
    assert ps.read_snapshot(R)["peer"]["status"] == "pending"
    assert _pre(run_hook, t, BASH) == "soft"
    entries.append(kit.peer_entry(kit.BODY))
    assert _pre(run_hook, _tx(tmp_path, entries), BASH) is None


def _waiting_read(tmp_path, run_hook):
    """A typed turn; an owner session's message waits in the queue and the
    daemon reads (does not claim) its receipt."""
    ps.write_merged_snapshot(R, kit.owner_snapshot())
    entries = _first_turn()
    _ups(run_hook, _tx(tmp_path, entries[:1]), TYPED)
    kit.put_receipt(kit.OWNER_RULES)
    assert ps.narrow_for_peer_join(R, kit.enqueue(kit.BODY)["content"]) is True
    assert ps.read_snapshot(R)["bypass_safety"] is True
    return entries + [kit.enqueue(kit.BODY), kit.tool_result(), kit.absorbed(kit.BODY)]


def _settle(how, run_hook, t):
    if how == "pick-up":
        _ups(run_hook, t, kit.envelope_text())
    else:
        _stop(run_hook, t)


@pytest.mark.parametrize("how", ["pick-up", "stop"])
def test_settling_narrows_by_every_receipt_claimed(tmp_path, run_hook, how):
    """A second receipt for the same text appeared after the read (another
    sender, a member): the claim takes it too, and it narrows the turn."""
    entries = _waiting_read(tmp_path, run_hook)
    kit.put_receipt(kit.member_rules(), pid=777, start=1)
    _settle(how, run_hook, _tx(tmp_path, entries))
    assert ps.read_snapshot(R)["bypass_safety"] is False
    assert _receipts_left() == 0


@pytest.mark.parametrize("how", ["pick-up", "stop"])
def test_settling_never_takes_this_sessions_own_receipt(tmp_path, run_hook, how):
    """The same text this session itself sent elsewhere: that receipt is
    for the session it went to."""
    entries = _waiting_read(tmp_path, run_hook)
    kit.put_receipt(kit.OWNER_RULES, sender=R, pid=555, start=2)
    _settle(how, run_hook, _tx(tmp_path, entries))
    left = list(peer_auth.store_dir().glob("*.json"))
    assert len(left) == 1
    assert json.loads(left[0].read_text())["sender_session"] == R


def test_the_turn_end_settles_nothing_while_the_lock_is_held(tmp_path, run_hook):
    import fcntl
    import os
    entries = _waiting_read(tmp_path, run_hook)
    fd = os.open(ps.lock_path(R), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        _stop(run_hook, _tx(tmp_path, entries))
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    assert _receipts_left() == 1
    assert ps.read_snapshot(R)["joined_peers"][-1]["queued"] is True


def test_a_turn_end_with_no_turn_marked_still_settles(tmp_path, run_hook):
    entries = _waiting_read(tmp_path, run_hook)
    ps.clear_turn_open(R)
    _stop(run_hook, _tx(tmp_path, entries))
    assert _receipts_left() == 0
    assert "queued" not in ps.read_snapshot(R)["joined_peers"][-1]


def test_a_new_conversation_settles_nothing(tmp_path, run_hook):
    """A SessionStart is no turn end: its (new, empty) transcript says
    nothing about the queue, so a waiting message keeps its receipt."""
    entries = _waiting_read(tmp_path, run_hook)
    ps.clear_turn_open(R)
    _tx(tmp_path, entries[:-2])  # the old transcript: the message still waits
    run_hook({"hook_event_name": "SessionStart", "source": "clear",
              "transcript_path": _tx(tmp_path, [], "new.jsonl"), "session_id": "s2"})
    assert _receipts_left() == 1
    assert ps.read_snapshot(R)["joined_peers"][-1]["queued"] is True
