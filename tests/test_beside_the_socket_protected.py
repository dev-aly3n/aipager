"""What lies beside the control socket is out of a restricted turn's reach.

The socket itself, the typing gates and the model-switch markers may not be
written: a folder planted in the socket's place keeps aipager from starting,
and a gate or marker of the turn's own holds the session's calls up or answers
for aipager. The flood signals name other chats, so they may not be read
either, like the hook spill folder. A member gets that far only in a session
whose folder holds the socket's (``/tmp`` without ``XDG_RUNTIME_DIR``).
"""

from __future__ import annotations

import os

import pytest

from aipager import instance, policy_snapshot, safety
from aipager.policy import Role
from aipager.safety import BUILTIN_ROLE_DEFAULTS

SOCKETS = {
    "tmp": {},
    "xdg": {"XDG_RUNTIME_DIR": "/run/user/4242"},
    "own": {"AIPAGER_SOCKET_PATH": "/srv/a/y.sock"},
    "instance": {"AIPAGER_INSTANCE_DIR": "/srv/i"},
}
#: name -> may a restricted turn read it.
BESIDE = {
    "aipager-gate-claude-x/typing": True,
    "aipager-gate-claude-x/typed": True,
    "aipager-modelswitch-claude-x.json": True,
    "aipager-flood-mute.json": False,
    "aipager-flood-backoff.json": False,
    "aipager-flood-mute.json/x": False,
    "aipager-spill-1000/ev-1.json": False,
}


@pytest.fixture(params=SOCKETS)
def socket(request, monkeypatch):
    for name in ("XDG_RUNTIME_DIR", "AIPAGER_SOCKET_PATH", "AIPAGER_INSTANCE_DIR"):
        monkeypatch.delenv(name, raising=False)
    for name, value in SOCKETS[request.param].items():
        monkeypatch.setenv(name, value)
    return instance.control_socket_path()


def _refused(tool: str, path: str, cwd: str = "/home/alice/app") -> bool:
    return bool(safety.path_violation(
        tool, {"file_path": path, "content": "x", "old_string": "a", "new_string": "b"},
        instance.spill_globs(), instance.no_write_globs(), cwd=cwd))


@pytest.mark.parametrize("name", BESIDE)
@pytest.mark.parametrize("tool", ["Write", "Edit"])
def test_none_of_them_can_be_written(socket, name, tool):
    folder = os.path.dirname(socket)
    assert _refused(tool, os.path.join(folder, name))
    assert _refused(tool, name, cwd=folder)              # as a session there would name it


@pytest.mark.parametrize("below", ["", "/x", "/x/y.txt"])
def test_neither_can_the_socket_nor_a_folder_in_its_place(socket, below):
    assert _refused("Write", socket + below)


@pytest.mark.parametrize("name", BESIDE)
def test_only_what_names_other_chats_is_hidden(socket, name):
    assert _refused("Read", os.path.join(os.path.dirname(socket), name)) is not BESIDE[name]


@pytest.mark.parametrize("name", ["aipager-files/k/a.txt", "notes.txt", "y.sock.txt",
                                  "aipager-gateway/main.py", "app/aipager.sock"])
def test_what_else_lies_there_is_not_touched(socket, name):
    assert not _refused("Write", os.path.join(os.path.dirname(socket), name))


def test_the_lists_every_rule_starts_from_have_them():
    assert set(instance.spill_globs()) <= set(safety.DENY_PATHS_NO_ACCESS)
    assert set(instance.no_write_globs()) <= set(safety.DENY_PATHS_NO_WRITE)


@pytest.mark.parametrize("name", ["user", "read_only"])
def test_a_members_rules_have_them(name):
    given = {k: tuple(v) if isinstance(v, (list, tuple)) else v
             for k, v in BUILTIN_ROLE_DEFAULTS[name].items()}
    rules = policy_snapshot.resolve_snapshot(Role(name=name, **given), None, None)
    assert set(instance.spill_globs()) <= set(rules["deny_paths_no_access"])
    assert set(instance.no_write_globs()) <= set(rules["deny_paths_no_write"])


def test_the_strictest_rules_have_them():
    rules = policy_snapshot.floor_snapshot()
    assert set(instance.no_write_globs()) <= set(rules["deny_paths_no_write"])
