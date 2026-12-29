"""Claude Code's "Trust this repository?" (batch s6b).

Measured with 2.1.355 to 2.1.358 (release harness test_105): in a git
repository only the entry of the repository's root counts, in a linked
worktree the main checkout's; a trusted folder above it does not. A yes for
the root lets the hooks of its settings.local.json run in a session of a
subfolder, so for a part of a repository the person is asked.
"""

from __future__ import annotations

import json
import os
import subprocess
from unittest.mock import AsyncMock, MagicMock

import pytest

from aipager import claude_bootstrap, claude_paths, safety
from aipager.bot import repo_trust, tap_gate
from aipager.dtach import inject
from tests.test_tap_gate import ADA, ALICE, BOB, GROUP, _answers, _session, _tap, gbot  # noqa: F401

NOW = "2.1.358"
YES = {"hasTrustDialogAccepted": True}


def _git(*args, cwd):
    subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@b.c", *args], cwd=cwd,
                   check=True, capture_output=True,
                   env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"})


@pytest.fixture
def place(tmp_path, monkeypatch):
    """A repository with a subfolder and a linked worktree, and Claude
    Code's global config."""
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr("aipager.daemon_secrets.build_session_env", lambda: {"HOME": str(home)})
    monkeypatch.setattr(safety, "holds_home_folder", lambda p: str(p) in str(home))
    repo = tmp_path / "code" / "shop"
    (repo / "api").mkdir(parents=True)
    _git("init", "-q", cwd=repo)
    _git("commit", "-q", "--allow-empty", "-m", "x", cwd=repo)
    _git("worktree", "add", "-q", str(tmp_path / "code" / "fix"), cwd=repo)

    class Place:
        config = home / ".claude.json"

        def trust(self, *folders):
            self.config.write_text(json.dumps({"projects": {str(f): YES for f in folders}}))

        def trusted(self):
            data = json.loads(self.config.read_text()) if self.config.exists() else {}
            return {k for k, v in data.get("projects", {}).items() if v.get("hasTrustDialogAccepted")}

        def asks(self, folder, version=NOW):
            paths = claude_paths.locate({"HOME": str(home)}, cwd=str(folder))
            return claude_bootstrap.repository_to_trust(str(folder), paths, version)
    p = Place()
    p.repo, p.sub, p.tree = repo, repo / "api", tmp_path / "code" / "fix"
    p.home = home
    return p


# ---- what Claude Code trusts --------------------------------------------------------

def test_a_repository_under_a_trusted_folder_gets_its_own_yes(place):
    """The folder a person starts a session in is answered; a trusted
    folder above a repository does not count for it."""
    place.trust(place.repo.parent)
    assert claude_bootstrap.ensure_folder_trusted(str(place.repo)) is True
    assert str(place.repo) in place.trusted()
    assert claude_bootstrap.ensure_folder_trusted(str(place.repo)) is False


@pytest.mark.parametrize("part", ["sub", "tree"])
def test_a_part_of_a_repository_is_asked_about(place, part):
    folder = getattr(place, part)
    assert place.asks(folder) == str(place.repo)
    place.trust(place.repo.parent, folder)
    assert place.asks(folder) == str(place.repo)
    place.trust(place.repo)
    assert place.asks(folder) is None


def test_the_repositorys_own_folder_and_a_plain_one_are_not(place, tmp_path):
    assert place.asks(place.repo) is None
    (tmp_path / "plain" / "x").mkdir(parents=True)
    assert place.asks(tmp_path / "plain" / "x") is None


@pytest.mark.parametrize("version", [None, "unknown", "2.1.354", "2.0.999"])
def test_a_claude_code_not_known_to_ask_starts_as_before(place, version):
    assert place.asks(place.sub, version) is None


# ---- the launch ----------------------------------------------------------------------

def test_the_session_is_not_started_and_the_sentence_carries_the_root(place, monkeypatch,
                                                                      run_async):
    from aipager import claude_resolve
    from types import SimpleNamespace
    chosen = SimpleNamespace(path="/bin/true", version=NOW, realpath=os.path.realpath("/bin/true"))
    monkeypatch.setattr(claude_resolve, "try_resolve_claude_binary",
                        lambda: SimpleNamespace(chosen=chosen))
    spawn = AsyncMock()
    monkeypatch.setattr(inject, "_create_subprocess_exec", spawn)
    monkeypatch.setattr(inject.Path, "is_socket", lambda self: False)
    ok, err = run_async(inject.launch_session("frontend", mode="ask", cwd=str(place.sub)))
    assert ok is False and isinstance(err, inject.RepositoryQuestion)
    assert err.root == str(place.repo)
    assert "shop" in err and str(place.repo.parent) not in err     # a group may read it
    spawn.assert_not_awaited()
    assert place.trusted() == set()


# ---- the question in the chat ---------------------------------------------------------

@pytest.fixture
def chat(gbot, place, monkeypatch, run_async):  # noqa: F811
    bot = gbot()
    bot._app.bot.send_message = AsyncMock()
    monkeypatch.setattr(repo_trust, "_ASKED", {})

    class Chat:
        def ask(self, root=None):
            bot._app.bot.send_message.reset_mock()
            run_async(repo_trust.offer(bot, GROUP, inject.repository_question(str(root or place.repo))))
            return bot._app.bot.send_message.await_args.kwargs

        def tap(self, card, who=ALICE):
            u, q = _tap(GROUP, who, card["reply_markup"].inline_keyboard[0][0].callback_data)
            run_async(bot._handle_callback(u, MagicMock()))
            return q
    c = Chat()
    c.bot = bot
    return c


def test_a_yes_writes_what_claude_code_writes(chat, place):
    card = chat.ask()
    assert "shop" in card["text"] and "hooks" in card["text"]
    chat.tap(card, ADA)
    assert place.trusted() == {str(place.repo)}
    assert place.asks(place.sub) is None and place.asks(place.tree) is None
    assert "over" in _answers(chat.tap(card))[0]           # once


def test_only_an_admin_says_yes(chat, place, monkeypatch):
    card = chat.ask()
    chat.tap(card, BOB)
    assert place.trusted() == set()
    monkeypatch.setattr(tap_gate, "required_capability", lambda *a, **k: tap_gate.VIEW)
    assert "admin" in _answers(chat.tap(card, BOB))[0]     # the handler's own check
    assert place.trusted() == set()
    assert tap_gate.NUMBERED_CAPS.count(("trepo", tap_gate.MANAGE)) == 1


def test_a_repository_that_holds_the_home_folder_has_no_button(chat, place):
    card = chat.ask(place.home)
    assert card["reply_markup"] is None and "terminal" in card["text"]
    assert claude_bootstrap.trust_repository(str(place.home)) is False


def test_an_answer_that_could_not_be_written_is_told(chat, place, monkeypatch):
    monkeypatch.setattr(claude_bootstrap, "_update_json", lambda *a, **k: False)
    card = chat.ask()
    assert "Couldn't write" in _answers(chat.tap(card))[0]
    assert repo_trust._ASKED


def test_another_launch_error_asks_nothing(chat, run_async):
    chat.bot._app.bot.send_message.reset_mock()
    run_async(repo_trust.offer(chat.bot, GROUP, "dtach not installed"))
    run_async(repo_trust.offer(chat.bot, None, inject.repository_question("/srv/shop")))
    chat.bot._app.bot.send_message.assert_not_awaited()


@pytest.mark.parametrize("way", ["new", "resume", "restart"])
def test_every_launch_of_the_daemon_asks(chat, monkeypatch, run_async, way, tmp_path):
    bot, err = chat.bot, inject.repository_question("/srv/shop")
    monkeypatch.setattr(inject, "launch_session", AsyncMock(return_value=(False, err)))
    offer = AsyncMock()
    monkeypatch.setattr(repo_trust, "offer", offer)
    if way == "new":
        name, said = run_async(bot.create_session("api", scope_chat_id=GROUP, mode="ask",
                                                      driver_user_id=ALICE))
        assert name == "" and said is err
    else:
        from aipager.state import Status
        sess = _session(bot, status=Status.GONE if way == "resume" else Status.IDLE)
        sess.claude_session_id, sess.cwd = "11111111-1111-4111-8111-111111111111", str(tmp_path)
        monkeypatch.setattr(inject, "kill_session", AsyncMock(return_value=True))
        monkeypatch.setattr(inject, "is_alive", AsyncMock(return_value=False))
        out = run_async(bot._do_resume_core(sess, driver_user_id=ALICE)
                        if way == "resume" else bot._restart_session_core(sess))
        assert out.ok is False and out.err is err
    offer.assert_awaited_once()
    assert offer.await_args.args[1:] == (GROUP, err)
