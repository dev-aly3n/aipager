"""The daemon reads a transcript in a thread (roadmap 8.175), so other events
are handled meanwhile. What a person sees must keep its order: the chunks of
one sentence on the card, and a Stop tap that really stops."""

from __future__ import annotations

import asyncio
import json

import pytest

from aipager.bot import notify as notify_mod
from tests.two_prompts_rig import S, Rig


@pytest.fixture
def rig(mk_bot, monkeypatch, run_async):
    return Rig(mk_bot, monkeypatch, run_async)


def _chunk(rig, text, message_id="m1"):
    return rig.bot.notify(rig.sess, "assistant_text", {
        "delta": text, "message_id": message_id, "index": 0, "final": False})


def test_chunks_that_arrive_during_a_read_stay_one_block_in_order(rig, monkeypatch):
    gate = asyncio.Event()

    async def prefetch(sess):
        await gate.wait()
    monkeypatch.setattr(notify_mod, "prefetch_transcript", prefetch)

    async def play():
        tasks = [asyncio.create_task(_chunk(rig, t)) for t in ("One. ", "Two. ", "Three.")]
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        gate.set()
        await asyncio.gather(*tasks)
    rig.run_async(play())
    assert [text for _at, text in rig.sess.stream_commentary] == ["One. Two. Three."]


def test_two_messages_during_a_read_are_two_blocks_in_order(rig, monkeypatch):
    gate = asyncio.Event()

    async def prefetch(sess):
        await gate.wait()
    monkeypatch.setattr(notify_mod, "prefetch_transcript", prefetch)

    async def play():
        tasks = [asyncio.create_task(_chunk(rig, t, m)) for t, m in
                 (("One.", "m1"), ("Two.", "m2"), (" More.", "m2"))]
        await asyncio.sleep(0)
        gate.set()
        await asyncio.gather(*tasks)
    rig.run_async(play())
    assert [text for _at, text in rig.sess.stream_commentary] == ["One.", "Two. More."]


def test_a_stop_tap_types_its_keys_whatever_arrives(rig, monkeypatch):
    """The turn's own Stop handled while the tap reads the queue left the tap
    with nothing to press, and Claude Code went on with the queued message."""
    sess = rig.sess
    sess.stream_hook_live = True
    sess.queued_targets = [{"msg_id": 77, "chat_id": None, "raw_text": "next"}]

    async def prefetch(s):
        rig.recv._recent_fingerprints.clear()
        await rig.recv._on_datagram(json.dumps({
            "session": S, "hook_event_name": "Stop", "transcript_path": "",
            "_seq": 9999}).encode())
    monkeypatch.setattr(notify_mod, "prefetch_transcript", prefetch)
    monkeypatch.setattr(notify_mod, "_exact_anchors_available", lambda s: True)
    rig.run_async(rig.bot._stop_session_core(sess))
    assert rig.keys[:2] == ["Escape", "Escape"]
