"""One receipt for one message: the same text sent to several sessions, a
message held for hours, a send that failed, an author who lost rights.

On 2026-12-23 one session sent the same text to five others. The first
receiver used up the receipts of all, so a real sender could not be verified
in the next; the last one waited two hours for its person to deliver it, past
the hour a receipt was kept."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from pathlib import Path

import pytest

from aipager import peer_auth
from aipager import policy_snapshot as ps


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
SHA = peer_auth.body_sha256(kit.BODY)
WHO = {"pid": kit.SENDER_PID, "start": kit.SENDER_START}
CHAIN = [dict(WHO)]


def _write(call, rules=None, authors=(1,), now=None, turn_origin="telegram"):
    assert peer_auth.write_receipt(
        sender_session=kit.SENDER, chain=CHAIN, message=kit.BODY,
        rules=rules or kit.OWNER_RULES, turn_origin=turn_origin,
        driver={"class": "owner", "labels": []}, via=None, sender_chat=None,
        tool_use_id=call, authors=authors, now=now)


def _bind(call, msg_id):
    return peer_auth.bind_receipt(SHA, tool_use_id=call, msg_id=msg_id)


def _claim(msg_id=None, **kw):
    return peer_auth.claim_receipts(SHA, **{**WHO, **kw}, msg_id=msg_id)


def _files():
    return sorted(p.name for p in peer_auth.store_dir().iterdir())


def test_each_receiver_takes_its_own_receipt():
    for n in range(5):
        _write(f"call{n}")
        assert _bind(f"call{n}", f"msg-{n}")
    for n in (3, 0, 4, 1, 2):
        got = _claim(f"msg-{n}")
        assert [r["tool_use_id"] for r in got] == [f"call{n}"]
    assert _files() == []


def test_a_receipt_bound_to_another_message_proves_nothing():
    _write("call1")
    _bind("call1", "msg-1")
    assert _claim("msg-2") == []
    assert len(_claim("msg-1")) == 1


def test_the_exact_send_decides_between_different_rights():
    """The same words sent in an owner's turn and in a member's."""
    _write("own")
    _write("member", kit.member_rules())
    _bind("own", "msg-o")
    _bind("member", "msg-m")
    assert _claim("msg-m")[0]["rules"]["bypass_safety"] is False
    assert _claim("msg-o")[0]["rules"]["bypass_safety"] is True


def test_a_receiver_faster_than_the_senders_hook_takes_an_unbound_one():
    _write("call1")
    _write("call2")
    _bind("call2", "msg-2")
    assert [r["tool_use_id"] for r in _claim("msg-1")] == ["call1"]
    assert not _bind("call1", "msg-1")
    assert len(_claim("msg-2")) == 1


def test_a_join_that_names_no_message_uses_up_nobody_elses():
    _write("call1")
    _write("call2")
    _bind("call1", "msg-1")
    _bind("call2", "msg-2")
    assert len(peer_auth.claim_receipts(SHA)) == 1
    assert len(_claim("msg-1")) == 1 and len(_claim("msg-2")) == 1


def test_a_join_that_names_no_message_leaves_the_last_bound_one():
    _write("call1")
    _bind("call1", "msg-1")
    assert len(peer_auth.claim_receipts(SHA)) == 1
    assert len(_claim("msg-1")) == 1


@pytest.mark.parametrize("order", [(1, 2), (2, 1)])
def test_two_sends_received_before_the_senders_hooks_run(order):
    """The first receiver takes one of two receipts not bound yet, whichever
    it is; the second must be left with the other."""
    for _ in range(6):  # the name that sorts first is random
        _write("call1")
        _write("call2")
        assert len(_claim("msg-1")) == 1
        for n in order:
            _bind(f"call{n}", f"msg-{n}")
        assert len(_claim("msg-2")) == 1
        assert _claim("msg-3") == []


def test_the_mark_of_a_taken_receipt_is_from_when_it_was_taken():
    _write("call1")
    old = time.time() - 600
    for p in peer_auth.store_dir().iterdir():
        os.utime(p, (old, old))
    assert len(_claim("msg-1")) == 1
    (mark,) = peer_auth.store_dir().iterdir()
    assert mark.name.endswith("~msg-1.taken")
    assert mark.stat().st_mtime > old + 300
    _write("call2")  # sweeps the store
    assert mark.exists()


def test_the_mark_of_a_taken_receipt_lasts_whenever_it_was_sent():
    """A send that waited on a question for minutes before it went out."""
    _write("call1")
    _write("call2")
    for p in peer_auth.store_dir().iterdir():
        os.utime(p, (time.time() - 600,) * 2)
    assert len(_claim("msg-1")) == 1
    _write("call3")  # sweeps the store
    for n in (1, 2, 3):
        _bind(f"call{n}", f"msg-{n}")
    assert len(_claim("msg-2")) == 1 and len(_claim("msg-3")) == 1


def test_a_day_of_sends_does_not_push_out_a_held_message():
    _write("held", now=time.time() - 3600)
    _bind("held", "msg-held")
    for p in peer_auth.store_dir().iterdir():
        os.utime(p, (time.time() - 3600,) * 2)
    for n in range(300):
        _write(f"call{n}")
    assert [r["tool_use_id"] for r in _claim("msg-held")] == ["held"]


def test_a_join_counts_every_right_it_cannot_tell_apart():
    _write("own")
    _write("member", kit.member_rules())
    _bind("own", "msg-o")
    got = peer_auth.claim_receipts(SHA)
    assert {r["tool_use_id"] for r in got} == {"own", "member"}
    assert len(_claim("msg-o")) == 1 and _claim("msg-m") == []


@pytest.mark.parametrize("bad", [None, "", 5, "a/b", "../x", "a~b", "x" * 65, "a.claimed"])
def test_an_unusable_message_id_binds_nothing(bad):
    _write("call1")
    before = _files()
    assert not _bind("call1", bad)
    assert _files() == before
    assert len(_claim(bad)) == 1


def test_another_call_or_process_binds_and_claims_nothing():
    _write("call1")
    assert not _bind("call2", "msg-1")
    assert not _bind(None, "msg-1")
    assert _claim("msg-1", pid=kit.SENDER_PID + 1) == []


def test_a_receipt_bound_while_it_is_claimed_is_still_found(monkeypatch):
    _write("call1")
    real, done = peer_auth._consume, []

    def consume(dfd, name, msg_id=None):
        if not done:
            done.append(_bind("call1", "msg-1"))
        return real(dfd, name, msg_id)
    monkeypatch.setattr(peer_auth, "_consume", consume)
    assert len(_claim("msg-1")) == 1
    assert done == [True] and _files() == []


def test_a_message_held_for_hours_is_still_verified():
    _write("call1", now=time.time() - 3 * 3600)
    _bind("call1", "msg-1")
    assert len(_claim("msg-1")) == 1


def test_a_receipt_a_day_old_is_not():
    _write("call1", now=time.time() - 24 * 3600 - 5)
    assert _claim() == []


# ---- the hook's side ---------------------------------------------------------------------

def _post(run_hook, call, response, event="PostToolUse"):
    run_hook({"hook_event_name": event, "tool_name": "SendMessage",
              "tool_use_id": call, "tool_input": {"to": "backend", "message": kit.BODY},
              "tool_response": response}, session=kit.SENDER)


def test_the_senders_hook_writes_and_binds_the_receipt(run_hook, monkeypatch, tmp_path):
    monkeypatch.setattr(peer_auth, "sender_chain", lambda *a, **k: CHAIN)
    snap = kit.owner_snapshot()
    snap["drivers"] = [{"user_id": 7, "label": "alice", "role": "owner"}]
    ps.write_merged_snapshot(kit.SENDER, snap)
    tx = kit.write_transcript(tmp_path / "s.jsonl", [kit.telegram_entry()])
    for n in (1, 2):
        payload = kit.pretool(tx, "SendMessage", {"to": "backend", "message": kit.BODY})
        payload.pop("session")
        run_hook({**payload, "tool_use_id": f"call{n}"}, session=kit.SENDER)
        _post(run_hook, f"call{n}", {"success": True, "msg_id": f"msg-{n}"})
    got = _claim("msg-2")
    assert [(r["tool_use_id"], r["authors"]) for r in got] == [("call2", [7])]
    assert len(_claim("msg-1")) == 1


@pytest.mark.parametrize("response", [None, "sent", [], {}, {"msg_id": 4}])
def test_a_result_without_an_id_leaves_the_receipt_unbound(run_hook, response):
    _write("call1")
    _post(run_hook, "call1", response)
    assert len(_claim("msg-1")) == 1


def test_a_failed_send_drops_only_its_own_receipt(run_hook, monkeypatch):
    monkeypatch.setattr(peer_auth, "sender_chain", lambda *a, **k: CHAIN)
    _write("call1")
    _write("call2")
    _post(run_hook, "call2", None, event="PostToolUseFailure")
    assert [r["tool_use_id"] for r in _claim()] == ["call1"]
    assert _claim() == []


# ---- the receiver's side -------------------------------------------------------------------

def test_two_receivers_of_one_text_are_both_verified(run_hook, tmp_path):
    for n in (1, 2):
        _write(f"call{n}")
        _bind(f"call{n}", f"msg-{n}")
    for n, name in ((1, "claude-one"), (2, "claude-two")):
        row = kit.peer_entry()
        row["origin"]["msg_id"] = f"msg-{n}"
        tx = str(tmp_path / f"{name}.jsonl")
        Path(tx).write_text("", encoding="utf-8")
        run_hook({"hook_event_name": "UserPromptSubmit", "prompt": kit.envelope_text(),
                  "transcript_path": tx}, session=name)
        kit.write_transcript(Path(tx), [row])
        run_hook({"hook_event_name": "Stop", "transcript_path": tx}, session=name)
        assert ps.read_snapshot(name)["peer"]["status"] == "verified"


def test_a_message_whose_id_no_receipt_has_stays_restricted(run_hook, tmp_path):
    _write("call1")
    _bind("call1", "msg-1")
    row = kit.peer_entry()
    row["origin"]["msg_id"] = "msg-other"
    tx = kit.write_transcript(tmp_path / "t.jsonl", [])
    run_hook({"hook_event_name": "UserPromptSubmit", "prompt": kit.envelope_text(),
              "transcript_path": tx})
    with open(tx, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    payload = kit.pretool(tx, "Bash", {"command": "ls"})
    payload.pop("session")
    assert "deny_tools" in run_hook(payload)
    assert ps.read_snapshot(kit.RECEIVER)["peer"]["status"] == "unverified"


def test_a_waiting_message_run_as_its_own_turn_takes_its_own(run_hook, tmp_path):
    """Narrowed while it waited (its receipt read, not taken), then run as
    the next turn: its own receipt, by its id."""
    from aipager.dtach import enforce
    _write("own")
    _write("member", kit.member_rules())
    _bind("own", "msg-o")
    _bind("member", "msg-m")
    snap = kit.owner_snapshot()
    snap["joined_peers"] = [{"body_sha256": SHA, "status": "verified", "queued": True}]
    ps.write_merged_snapshot(kit.RECEIVER, snap)
    origin = {**kit.peer_entry()["origin"], "msg_id": "msg-m"}
    enforce._own_turn_of_a_waiting_message(kit.RECEIVER, SHA, {"entry_origin": origin})
    assert ps.read_snapshot(kit.RECEIVER)["bypass_safety"] is False
    assert len(_claim("msg-o")) == 1 and _claim("msg-m") == []


# ---- an author who lost rights ---------------------------------------------------------------

def test_receipts_go_when_they_are_called_stale():
    _write("call1", authors=(1,))
    _write("call2", authors=(2,))
    assert peer_auth.drop_receipts_where(lambda r: 2 in r["authors"]) == 1
    assert [r["tool_use_id"] for r in _claim()] == ["call1"]


def test_a_receipt_taken_while_the_stale_ones_go_keeps_its_mark(monkeypatch):
    """Its sender's hook still needs the mark."""
    _write("call1")
    real, taken = peer_auth._read_at, []

    def read(dfd, name):
        if not taken:
            taken.append(1)
            assert peer_auth._consume(dfd, name, "msg-1")
        return real(dfd, name)
    monkeypatch.setattr(peer_auth, "_read_at", read)
    assert peer_auth.drop_receipts_where(lambda r: True) == 0
    assert [n.endswith("~msg-1.taken") for n in _files()] == [True]


def test_a_receipt_that_cannot_be_judged_goes():
    _write("call1")
    assert peer_auth.drop_receipts_where(lambda r: 1 / 0) == 1
    assert _claim() == []


