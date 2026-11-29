"""Scenario 20: model and effort, per session and as the chat's default.

alice (the owner) in her private chat:

- ``/model new opus``: the chat's model for new sessions (no session runs,
  so no offer), then ``/new ft20a`` starts on it;
- ``/effort ft20a high``: typed into the session as exactly
  ``/effort high`` and confirmed ("is now on effort high");
- /settings -> 🆕 New sessions -> Model -> Sonnet: saved, then the offer
  "Switch the running session too?"; "🔁 Switch running sessions too"
  draws the warning (⚠️ heading, the cache re-read sentence, a red
  "⚠️ Switch 1 session" button); its confirm switches ft20a and the report
  lists it;
- ``/effort new low`` with "🆕 New sessions only": ft20a keeps its effort,
  and ``/new ft20b`` starts at effort low (``--effort low``).

Both modes. The stand-in plays Claude Code 2.1.328's ``/model`` and
``/effort`` (local commands, the status line's ``model.id`` and
``effort.level``); with real Claude the replies and cards are the oracle.
"""

from __future__ import annotations

from tests.e2e.fake_telegram import instance as fti
from tests.e2e.faketg import conftest as ftc
from tests.e2e.faketg import flows

DM = fti.DM_ID
A, B = "ft20a", "ft20b"


def _send(inst, text: str) -> int:
    since = inst.fake.mark()
    inst.fake.inject_text(DM, fti.user(fti.ALICE), text)
    return since


def _tap(inst, msg: dict, data: str) -> str:
    fake = inst.fake
    cb = fake.inject_callback(fti.user(fti.ALICE), fake.message(DM, msg["message_id"]), data)
    return flows.wait_toast(fake, cb)


def _button(msg: dict | None, text: str) -> dict:
    kb = ((msg or {}).get("reply_markup") or {}).get("inline_keyboard") or []
    for row in kb:
        for b in row:
            if text in b.get("text", ""):
                return b
    raise AssertionError(f"no button {text!r} in {kb}")


def _local(inst, name: str, command: str) -> list[dict]:
    return [e for e in inst.standin_log(name)
            if e.get("event") == "local_command" and e.get("command") == command]


def test_model_and_effort_per_session_and_default(fresh):
    inst, fake = fresh, fresh.fake
    standin = ftc.claude_mode() == "standin"

    # The chat's model for new sessions, before any session runs.
    since = _send(inst, "/model new opus")
    flows.wait_text(fake, DM, "New sessions", since=since, timeout=60)
    name_a = inst.new_session(DM, fti.ALICE, A)
    if standin:
        start = next(e for e in inst.standin_log(name_a) if e.get("event") == "start")
        assert "--model" in start["argv"] and "opus" in start["argv"], start["argv"]
    # A first turn: the status line reports the model and effort.
    flows.control(inst, DM, fti.ALICE, name_a, "pingft20")
    flows.settle(fake)

    # Per-session effort.
    since = _send(inst, f"/effort {A} high")
    flows.wait_text(fake, DM, f"{A} is now on effort high", since=since, timeout=90)
    if standin:
        assert [e["value"] for e in _local(inst, name_a, "effort")] == ["high"]
    flows.settle(fake)

    # /settings -> New sessions -> Model -> Sonnet, then "also running".
    since = _send(inst, "/settings")
    menu, data = fake.wait_button(DM, "New sessions", since=since, timeout=60)
    _tap(inst, menu, data)
    screen, data = fake.wait_button(DM, "Model:", since=since, timeout=60)
    _tap(inst, screen, data)
    models, data = fake.wait_button(DM, "Sonnet", since=since, timeout=60)
    _tap(inst, models, data)
    flows.wait_text(fake, DM, "Switch the running session too?", since=since, timeout=60)
    offer, data = fake.wait_button(DM, "Switch running sessions too", since=since, timeout=60)
    _tap(inst, offer, data)
    flows.wait_text(fake, DM, "This uses a lot of tokens", since=since, timeout=60)
    warning = fake.message(DM, offer["message_id"])
    assert warning["text"].startswith("⚠️"), warning["text"]
    assert "without the prompt cache" in warning["text"], warning["text"]
    go = _button(warning, "Switch 1 session")
    assert go["text"].startswith("⚠️"), go
    assert go.get("style") == "danger", go
    if standin:
        assert _local(inst, name_a, "model") == [], "switched before the warning's confirm"
    _tap(inst, warning, go["callback_data"])
    report = flows.wait_text(fake, DM, f"{A}: now", since=since, timeout=120)
    assert "Running sessions, switched to Sonnet" in report.text, report.text
    if standin:
        assert "Sonnet 5.5" in report.text, report.text
        assert [e["value"] for e in _local(inst, name_a, "model")] == ["sonnet"]
    flows.settle(fake)

    # The effort default, new sessions only: ft20a keeps high.
    since = _send(inst, "/effort new low")
    offer, data = fake.wait_button(DM, "New sessions only", since=since, timeout=60)
    _tap(inst, offer, data)
    flows.wait_text(fake, DM, "Only new sessions get it.", since=since, timeout=60)
    if standin:
        assert [e["value"] for e in _local(inst, name_a, "effort")] == ["high"]

    name_b = inst.new_session(DM, fti.ALICE, B)
    if standin:
        start = next(e for e in inst.standin_log(name_b) if e.get("event") == "start")
        argv = start["argv"]
        assert "--effort" in argv and argv[argv.index("--effort") + 1] == "low", argv
    flows.control(inst, DM, fti.ALICE, name_b, "pingft20b")
    flows.settle(fake)
    since = _send(inst, f"/effort {B}")
    flows.wait_text(fake, DM, "is on effort low", since=since, timeout=60)
