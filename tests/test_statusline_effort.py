"""The statusline carries the model id and the effort level in force.

``aipager-statusline`` forwards ``model.id`` and ``effort.level`` (``""``
when the payload has no ``effort``: a model without effort); the receiver
stores them, and a datagram without the ``effort_level`` key (an older
hook binary) leaves the stored effort as it is. The status-file parser
reads both too."""

from __future__ import annotations

import itertools
import json
import time
from unittest.mock import AsyncMock

import pytest

from aipager import statusline_file
from aipager.dtach import hook_receiver as hr
from aipager.dtach import statusline_notify
from aipager.state import SessionRegistry

_seq = itertools.count(1)


def test_hook_reads_the_level_or_empty():
    assert statusline_notify._effort_level({"effort": {"level": "high"}}) == "high"
    assert statusline_notify._effort_level({}) == ""
    assert statusline_notify._effort_level({"effort": None}) == ""
    assert statusline_notify._effort_level({"effort": {"level": 3}}) == ""


def test_status_file_parse():
    sl = statusline_file.parse({"model": {"id": "claude-opus-5-5", "display_name": "Opus 5.5"},
                                "effort": {"level": "xhigh"}})
    assert (sl.model_id, sl.effort, sl.model) == ("claude-opus-5-5", "xhigh", "Opus 5.5")
    assert statusline_file.parse({}).effort is None


@pytest.fixture
def receiver(tmp_state_file):
    reg = SessionRegistry()
    return hr.HookReceiver(reg, AsyncMock()), reg


def _send(rcv, run_async, **extra):
    msg = {"type": "statusline", "session": "claude-x1", "context_pct": 10,
           "total_output": 1, "cost_usd": 0, "model_name": "Opus 5.5", "seq": next(_seq)}
    msg.update(extra)
    run_async(rcv._on_datagram(json.dumps(msg).encode()))


def test_model_id_and_effort_are_stored(receiver, run_async):
    rcv, reg = receiver
    before = time.monotonic()
    _send(rcv, run_async, model_id="claude-opus-5-5", effort_level="high")
    sess = reg.get("claude-x1")
    assert sess.model_id == "claude-opus-5-5"
    assert sess.effort_level == "high"
    assert sess.effort_reported_at >= before


def test_an_empty_level_means_no_effort(receiver, run_async):
    rcv, reg = receiver
    _send(rcv, run_async, model_id="claude-haiku-4-5", effort_level="")
    assert reg.get("claude-x1").effort_level == ""


def test_absent_key_leaves_it_unchanged(receiver, run_async):
    rcv, reg = receiver
    _send(rcv, run_async, model_id="claude-opus-5-5", effort_level="low")
    sess = reg.get("claude-x1")
    stamp = sess.effort_reported_at
    _send(rcv, run_async)
    assert sess.effort_level == "low"
    assert sess.effort_reported_at == stamp

