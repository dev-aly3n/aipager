"""Black-box rig for the model and effort settings (design.md "Success
criteria", entrypoints.md). No assertions, no production logic.

The world: one group chat (owner, admin, a ``user`` member, a read-only
member) and the member's private chat, real built-in roles, a bot with a
mocked Telegram, and a stand-in Claude Code behind the sanctioned seams:

- what is typed: ``inject.send_text_and_enter`` (text) and ``inject._run``
  (raw keys, e.g. Escape);
- what Claude Code reports back: real ``statusline`` datagrams fed to a real
  ``HookReceiver`` (entrypoints.md "Events"), the session record a
  terminal dialog leaves under ``<config>/sessions/<pid>.json``, and the
  ``modelSettings`` default it saves in its user settings;
- the polling clock: ``session_ops._sleep`` (design.md section 3), here a
  short real yield so the rest of the loop runs.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import itertools
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import urlencode

import pytest
from aiohttp.test_utils import TestClient, TestServer

from aipager import claude_jobs, claude_paths, statusline_file
from aipager.bot import session_ops
from aipager.dtach import hook_receiver as hr
from aipager.dtach import inject
from aipager.miniapp.server import SCOPE_HEADER, MiniAppServer
from aipager.policy import load_policy
from aipager.scope import Member, Scope
from aipager.state import Status

GROUP = -1001
ALICE, BOB, RO, DAVE, ZED = 1, 2, 3, 4, 9     # owner, user, read_only, admin, other chat
BOB_DM = BOB
OTHER = -2002                                  # another group chat
BOT_TOKEN = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
ESC = b"\x1b"
OPUS = "claude-opus-5-5"
#: What Claude Code resolves a typed /model word to (id, display name).
_MODELS = {"opus": (OPUS, "Opus 5.5"), "sonnet": ("claude-sonnet-5-5", "Sonnet 5.5"),
           "haiku": ("claude-haiku-5-5", "Haiku 5.5"),
           "claude-opus-5-5": (OPUS, "Opus 5.5")}


@pytest.fixture(autouse=True)
def _configured_bot_token(monkeypatch):
    monkeypatch.setattr("aipager.config.BOT_TOKEN", BOT_TOKEN)


@pytest.fixture(autouse=True)
def _no_marker(monkeypatch):
    """The PreModelSwitch marker file is not under test here."""
    monkeypatch.setattr("aipager.dtach.model_switch_marker.write_marker",
                        lambda *a, **k: True)
    monkeypatch.setattr("aipager.dtach.model_switch_marker.clear_marker",
                        lambda *a, **k: None)


def _policy():
    return load_policy(Path("/nonexistent/p.yaml"), Path("/nonexistent/p.d"))


@dataclass
class Behaviour:
    """How the stand-in Claude Code answers a typed ``/effort <level>``."""
    kind: str = "ok"          # ok | silent | dialog | cap | keep
    cap_to: str = "high"
    auto_to: str = "medium"
    save: bool = False        # write modelSettings.<id>.effortLevel like 2.1.328
    model_reply: bool = True  # report a typed /model on the statusline


@dataclass
class Rig:
    bot: object
    mp: object
    cfg: Path
    roots: dict
    recv: object
    typed: list = field(default_factory=list)      # (session name, text)
    keys: list = field(default_factory=list)       # raw bytes through inject._run
    behaviour: dict = field(default_factory=dict)  # session name -> Behaviour
    pids: dict = field(default_factory=dict)       # session name -> fake pid
    tasks: list = field(default_factory=list)
    seq: object = field(default_factory=lambda: itertools.count(1))
    real_typing: bool = False
    on_sleep: object = None   # async callable, run once at the next poll sleep

    # ---- sessions ---------------------------------------------------------

    def session(self, label, chat=GROUP, *, status=Status.IDLE, model_id=OPUS,
                effort="medium", model_name="Opus 5.5", name=None, report=True):
        name = name or f"claude-{label}"
        s = self.bot.registry.get_or_create(name)
        s.label = label
        s.scope_chat_id = chat
        s.scope_kind = "group" if chat < 0 else "dm"
        s.cwd = self.roots.get(chat, "/tmp/elsewhere")
        s.model_name = model_name
        s.claude_session_id = f"conv-{label}"
        pid = 4100 + len(self.pids)
        self.pids[name] = pid
        s.claude_pid = pid
        self.bot.registry.transition(name, status)
        self.behaviour.setdefault(name, Behaviour())
        if report and model_id is not None:
            self.statusline(name, model_id=model_id, effort=effort)
        return s

    # ---- what Claude Code reports ------------------------------------------

    def _datagram(self, name, *, model_id, effort):
        msg = {"type": "statusline", "session": name, "context_pct": 3,
               "session_id": f"conv-{self.bot.registry.get(name).label}",
               "seq": next(self.seq)}
        if model_id is not None:
            msg["model_id"] = model_id
        if effort is not None:
            msg["effort_level"] = effort
        return json.dumps(msg).encode()

    def statusline(self, name, *, model_id=OPUS, effort="medium"):
        """Feed one statusline datagram right now (synchronously)."""
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(self.recv._on_datagram(
                self._datagram(name, model_id=model_id, effort=effort)))
        finally:
            loop.close()

    async def astatusline(self, name, *, model_id=OPUS, effort="medium", delay=0.05):
        await asyncio.sleep(delay)
        await self.recv._on_datagram(self._datagram(name, model_id=model_id, effort=effort))

    def record(self, name, **fields):
        pid = self.pids[name]
        path = self.cfg / "sessions" / f"{pid}.json"
        body = {"pid": pid, "kind": "interactive",
                "sessionId": f"conv-{self.bot.registry.get(name).label}",
                "procStart": "777", **fields}
        path.write_text(json.dumps(body))
        return path

    def dialog_open(self, name):
        self.record(name, status="waiting", waitingFor="dialog open",
                    statusUpdatedAt=int(time.time() * 1000))

    def dialog_closed(self, name):
        self.record(name, status="idle", statusUpdatedAt=int(time.time() * 1000))

    def settings_path(self):
        return claude_paths.DEFAULT_CONFIG_HOME / "settings.json"

    def write_settings(self, data):
        p = self.settings_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data))

    def read_settings(self):
        p = self.settings_path()
        return json.loads(p.read_text()) if p.exists() else None

    # ---- what was typed ----------------------------------------------------

    def typed_into(self, name):
        return [t for n, t in self.typed if n == name]

    def effort_typed(self, name=None):
        return [(n, t) for n, t in self.typed
                if t.startswith("/effort") and (name is None or n == name)]

    def escapes(self):
        return [k for k in self.keys if k == ESC or k.endswith(b"\x1b") and len(k) <= 2]

    # ---- the stand-in's reaction ------------------------------------------

    def _react(self, name, body):
        sess = self.bot.registry.get(name)
        b = self.behaviour.get(name, Behaviour())
        loop = asyncio.get_running_loop()
        if body.startswith("/effort "):
            level = body.split(" ", 1)[1].strip()
            if b.kind == "silent":
                return
            if b.kind == "dialog":
                self.dialog_open(name)
                return
            now = {"ok": b.auto_to if level == "auto" else level,
                   "cap": b.cap_to, "keep": sess.effort_level}[b.kind]
            if b.save and b.kind == "ok" and level != "max":
                data = self.read_settings() or {}
                table = data.setdefault("modelSettings", {})
                table[sess.model_id or OPUS] = (
                    {} if level == "auto" else {"effortLevel": level})
                self.write_settings(data)
            self.tasks.append(loop.create_task(self.astatusline(
                name, model_id=sess.model_id or OPUS, effort=now)))
        elif body.startswith("/model ") and b.model_reply:
            want = body.split(" ", 1)[1].strip()
            model_id, shown = _MODELS.get(want.lower(), (want, want))
            path = statusline_file.status_file_path(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({
                "session_id": sess.claude_session_id,
                "model": {"id": model_id, "display_name": shown},
                "effort": {"level": sess.effort_level or "medium"}}))
            self.tasks.append(loop.create_task(self.astatusline(
                name, model_id=model_id, effort=sess.effort_level)))
            # The display name the daemon shows comes from the statusline;
            # the stand-in sets it the way the model tests on main do.
            loop.call_later(0.05, setattr, sess, "model_name", shown)

    def on_key(self, data: bytes):
        if data == ESC:
            for name in list(self.pids):
                p = self.cfg / "sessions" / f"{self.pids[name]}.json"
                if p.exists() and '"waiting"' in p.read_text():
                    self.dialog_closed(name)

    # ---- chat / Mini App drivers ------------------------------------------

    def cmd(self, run_async, handler, text, *, user_id, chat_id):
        u = _cmd(text, user_id=user_id, chat_id=chat_id)
        ctx = MagicMock()
        ctx.args = text.split()[1:]
        ctx.bot = MagicMock(id=87654321)
        run_async(getattr(self.bot, handler)(u, ctx))
        return u

    def tap(self, run_async, data, *, user_id, chat_id, msg_id=50):
        u, q = _tap(chat_id, user_id, data, msg_id=msg_id)
        run_async(self.bot._handle_callback(u, MagicMock()))
        return q

    def http(self, run_async, fn):
        srv = MiniAppServer(self.bot, self.bot.registry, port=8765)
        self.srv = srv

        async def _go():
            client = TestClient(TestServer(srv._build_app()))
            await client.start_server()
            try:
                return await fn(client)
            finally:
                await client.close()
        return run_async(_go())


def _cmd(text, *, user_id, chat_id):
    u = MagicMock()
    u.effective_chat = MagicMock(id=chat_id,
                                 type="private" if chat_id > 0 else "supergroup")
    u.effective_user = MagicMock(id=user_id, username=f"u{user_id}",
                                 first_name="U", last_name="")
    m = MagicMock()
    m.text = text
    m.caption = None
    m.message_id = 400
    m.reply_to_message = None
    m.quote = None
    m.external_reply = None
    m.forward_origin = None
    m.via_bot = None
    m.media_group_id = None
    m.chat = u.effective_chat
    m.from_user = u.effective_user
    m.reply_text = AsyncMock(return_value=MagicMock(message_id=901))
    u.message = m
    u.effective_message = m
    u.callback_query = None
    return u


def _tap(chat_id, user_id, data, *, msg_id=50):
    q = MagicMock()
    q.data = data
    q.from_user = MagicMock(id=user_id)
    q.message = MagicMock()
    q.message.chat = MagicMock(id=chat_id)
    q.message.chat_id = chat_id
    q.message.message_id = msg_id
    q.message.text = "card"
    q.message.edit_text = AsyncMock()
    q.answer = AsyncMock()
    q.edit_message_text = AsyncMock()
    q.edit_message_reply_markup = AsyncMock()
    u = MagicMock()
    u.callback_query = q
    u.effective_chat = q.message.chat
    u.effective_user = q.from_user
    u.message = None
    return u, q


# ---- reading what the bot showed ----------------------------------------------

def replies(u):
    return [c.args[0] if c.args else c.kwargs.get("text", "")
            for c in u.message.reply_text.await_args_list]


def reply_markups(u):
    return [c.kwargs.get("reply_markup") for c in u.message.reply_text.await_args_list]


def edited(q):
    return [c.args[0] if c.args else c.kwargs.get("text", "")
            for c in q.edit_message_text.await_args_list]


def answers(q):
    out = []
    for c in q.answer.await_args_list:
        if c.args:
            out.append(c.args[0])
        elif "text" in c.kwargs:
            out.append(c.kwargs["text"])
    return out


def buttons(markup):
    """[(text, callback_data, style)] of an InlineKeyboardMarkup (or None)."""
    if markup is None or not hasattr(markup, "inline_keyboard"):
        return []
    out = []
    for row in markup.inline_keyboard:
        for b in row:
            style = None
            api = getattr(b, "api_kwargs", None) or {}
            style = api.get("style") or getattr(b, "style", None)
            out.append((b.text, b.callback_data, style))
    return out


def rows(markup):
    if markup is None or not hasattr(markup, "inline_keyboard"):
        return []
    return [[b.callback_data for b in row] for row in markup.inline_keyboard]


def every_markup(*mocks):
    """Every reply_markup handed to any of these mocks, in call order."""
    out = []
    for m in mocks:
        for c in m.mock_calls:
            kw = c[2] if len(c) > 2 else {}
            if isinstance(kw, dict) and kw.get("reply_markup") is not None:
                out.append(kw["reply_markup"])
    return out


def every_text(*mocks):
    out = []
    for m in mocks:
        for c in m.mock_calls:
            args, kw = c[1], c[2]
            if args and isinstance(args[0], str):
                out.append(args[0])
            if isinstance(kw, dict) and isinstance(kw.get("text"), str):
                out.append(kw["text"])
    return out


def init_data(user_id):
    fields = {"auth_date": str(int(time.time())),
              "user": json.dumps({"id": user_id, "first_name": "Test"})}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def hdr(user_id, chat):
    return {"X-Telegram-Init-Data": init_data(user_id), SCOPE_HEADER: str(chat)}


@pytest.fixture(autouse=True)
def _throwaway_home(tmp_path, monkeypatch):
    home = tmp_path / "home" / "op"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))


@pytest.fixture
def rig(mk_bot, monkeypatch, tmp_path, tmp_state_file):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    base = Path.home() / "work"
    roots = {GROUP: str(base / "team"), BOB_DM: str(base / "bob"),
             OTHER: str(base / "other")}
    for r in roots.values():
        Path(r).mkdir(parents=True, exist_ok=True)
    scopes = [
        Scope(chat_id=GROUP, kind="group", label="team", root=roots[GROUP], members=(
            Member(id=ALICE, label="alice", role="owner"),
            Member(id=BOB, label="bob", role="user"),
            Member(id=RO, label="ro", role="read_only"),
            Member(id=DAVE, label="dave", role="admin"),
        )),
        Scope(chat_id=BOB_DM, kind="dm", label="bob DM", root=roots[BOB_DM],
              members=(Member(id=BOB, label="bob", role="user"),)),
        Scope(chat_id=OTHER, kind="group", label="other", root=roots[OTHER],
              members=(Member(id=ZED, label="zed", role="admin"),
                       Member(id=ALICE, label="alice", role="owner"))),
    ]
    bot = mk_bot(scopes=scopes)
    bot.policy = _policy()
    bot._app.bot.id = 999
    bot._app.bot.username = "aipager_test_bot"
    ids = itertools.count(900)
    bot._app.bot.send_message = AsyncMock(
        side_effect=lambda *a, **kw: MagicMock(message_id=next(ids)))
    bot._app.bot.delete_message = AsyncMock()
    bot._app.bot.edit_message_text = AsyncMock()
    bot._app.bot.edit_message_reply_markup = AsyncMock()
    for name in ("_card_for_injected", "_react", "_maybe_update_bot_name",
                 "_update_bot_commands", "_edit_busy_raw", "_send_busy_and_animate"):
        setattr(bot, name, AsyncMock())
    bot._start_animation = MagicMock()
    bot._stop_animation = MagicMock()
    bot._mark_driver = MagicMock()
    bot._build_reply_context = MagicMock(return_value="")
    bot._edit_busy_rich = AsyncMock(return_value=True)
    bot._resume_animation_if_dead = MagicMock(return_value=False)

    # Claude Code's session records (terminal dialogs) under tmp_path.
    cfg = tmp_path / "claude-config"
    (cfg / "sessions").mkdir(parents=True)
    monkeypatch.setattr(claude_jobs, "config_dir", lambda: cfg)
    monkeypatch.setattr(claude_jobs, "_proc_start", lambda pid: 777)
    monkeypatch.setattr(claude_jobs, "_ppid", lambda pid: None)
    monkeypatch.setattr(claude_jobs, "_dtach_pids", lambda name: [])
    monkeypatch.setattr(claude_jobs, "_pid_alive", lambda pid: True)

    recv = hr.HookReceiver(bot.registry, AsyncMock())
    r = Rig(bot=bot, mp=monkeypatch, cfg=cfg, roots=roots, recv=recv)

    real_send = inject.send_text_and_enter

    async def send_text_and_enter(name, body, *a, **kw):
        r.typed.append((name, body))
        ok = True
        if r.real_typing:
            # The real typing path, down to inject._run (captured), so
            # aipager's own write stamps are real.
            ok = await real_send(name, body, *a, **kw)
        r._react(name, body)
        return ok

    async def run(args, stdin=b"", timeout=5):
        r.keys.append(bytes(stdin))
        r.on_key(bytes(stdin))
        return True, ""

    async def nosleep(_s):
        return None

    async def ops_sleep(seconds):
        # A short real yield: the stand-in's statusline task gets to run.
        hook, r.on_sleep = r.on_sleep, None
        if hook is not None:
            await hook()
        await asyncio.sleep(min(seconds, 0.01))

    monkeypatch.setattr(inject, "send_text_and_enter", send_text_and_enter)
    monkeypatch.setattr(inject, "_run", run)
    monkeypatch.setattr(inject, "_key_gap_sleep", nosleep)
    monkeypatch.setattr(inject, "_gate_sleep", nosleep)
    monkeypatch.setattr(inject, "is_alive", AsyncMock(return_value=True))
    monkeypatch.setattr(session_ops, "_sleep", ops_sleep)
    return r


@pytest.fixture
def launched(monkeypatch):
    seen: list = []

    async def _launch(short, **kw):
        seen.append((short, kw))
        return True, ""

    monkeypatch.setattr(inject, "launch_session", _launch)
    monkeypatch.setattr(inject, "list_sessions", AsyncMock(return_value=[]))
    return seen


@pytest.fixture
def h():
    """The helpers above, for the test files (this folder is no package)."""
    from types import SimpleNamespace
    return SimpleNamespace(
        GROUP=GROUP, ALICE=ALICE, BOB=BOB, RO=RO, DAVE=DAVE, ZED=ZED,
        BOB_DM=BOB_DM, OTHER=OTHER, ESC=ESC, OPUS=OPUS, Behaviour=Behaviour,
        replies=replies, reply_markups=reply_markups, edited=edited,
        answers=answers, buttons=buttons, rows=rows, every_markup=every_markup,
        every_text=every_text, hdr=hdr, Status=Status)
