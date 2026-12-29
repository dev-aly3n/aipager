"""Every variable the hook reads from its environment, and why a project's
``env`` cannot turn it against aipager (batch s6b).

Claude Code hands a project's ``env`` to the hooks. A variable the hook
finds a place or a decision with must be pinned (``hook_guard``), or never
come from a project (Claude Code takes some from none: measured with
2.1.358, release harness test_84, 87 and 103), or be harmless for a reason.
A new read fails here until it is sorted into one of these.
"""

from __future__ import annotations

import ast
import re

import pytest

from aipager import hook_guard
from tests.test_i18n_hook_isolation import REPO, static_closure

#: Claude Code itself takes none of these from a project, or sets them over it.
NOT_FROM_A_PROJECT = {"HOME", "CLAUDE_CONFIG_DIR", "TMP", "TEMP", "CLAUDE_PID", "CLAUDE_JOB_DIR",
                      "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PROJECT_DIR"}
HARMLESS = {
    "PYTEST_CURRENT_TEST": "only makes the guard against tests writing in the real home stricter",
    "AIPAGER_TEST_GUARD": "the same guard's, on Windows",
    "AIPAGER_TEST_PROFILE": "the same guard's, on Windows",
    "USERPROFILE": "the same guard's, on Windows",
    # config.py: the daemon's own settings; the hook loads the module for
    # its constants and decides nothing with these.
    "CLAUDE_TG_BOT_TOKEN": "the daemon's", "CLAUDE_TG_CHAT_ID": "the daemon's",
    "MINIAPP_ENABLED": "the daemon's", "MINIAPP_PORT": "the daemon's",
    "MINIAPP_PUBLIC_URL": "the daemon's",
}
HARMLESS_PREFIX = {"TUNNEL_": "the daemon's", "AIPAGER_VOICE_": "the daemon's",
                   "WHISPER_": "the daemon's"}
PINNED = {*hook_guard.ALWAYS_PINNED, *hook_guard.MEMBERS_PINNED, hook_guard.SESSION_VAR,
          getattr(hook_guard, "WATCH_VAR", hook_guard.SESSION_VAR)}
#: What a call reads without naming it.
READS = {"expanduser": "HOME", "home": "HOME", "gettempdir": "TMPDIR"}


def _constants(tree) -> dict[str, str]:
    return {t.id: n.value.value for n in tree.body if isinstance(n, (ast.Assign, ast.AnnAssign))
            for t in (n.targets if isinstance(n, ast.Assign) else [n.target])
            if isinstance(t, ast.Name) and isinstance(n.value, ast.Constant)
            and isinstance(n.value.value, str)}


_ALL: dict[str, str] = {}


def _files():
    for mod in sorted(static_closure()):
        path = REPO / (mod.replace(".", "/") + ".py")
        yield path if path.exists() else REPO / mod.replace(".", "/") / "__init__.py"


def _names_env(node) -> bool:
    text = ast.unparse(node)
    return bool(re.search(r"\benviron\b(?!.*\()", text)) or text in ("env", "os")


def reads(tree) -> set[str]:
    """The names *tree* reads: ``environ["X"]``, ``environ.get("X")``,
    ``getenv("X")``, ``"X" in environ``, also through a constant's name.
    A name nobody can tell from the source is ``"?"``."""
    own = {**_ALL, **_constants(tree)}
    found: set[str] = set()

    def add(node):
        if isinstance(node, ast.Constant):
            found.add(str(node.value))
        elif isinstance(node, (ast.Name, ast.Attribute)):
            found.add(own.get(node.id if isinstance(node, ast.Name) else node.attr, "?"))
        else:
            found.add("?")
    for n in ast.walk(tree):
        if isinstance(n, ast.Subscript) and re.search(r"environ$", ast.unparse(n.value)):
            add(n.slice)
        elif isinstance(n, ast.Compare) and isinstance(n.ops[0], (ast.In, ast.NotIn)) \
                and re.search(r"environ$", ast.unparse(n.comparators[0])):
            add(n.left)
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
            if n.func.attr in ("get", "pop", "setdefault") and _names_env(n.func.value) and n.args \
                    or n.func.attr == "getenv":
                add(n.args[0])
            elif n.func.attr in READS:
                found.add(READS[n.func.attr])
    # (``env`` is also what some code calls a message's envelope.)
    return {n for n in found if n == "?" or re.fullmatch(r"[A-Z][A-Z0-9_]*", n)}


@pytest.fixture(scope="module")
def found() -> dict[str, set[str]]:
    trees = {p: ast.parse(p.read_text(encoding="utf-8")) for p in _files()}
    for tree in trees.values():
        _ALL.update(_constants(tree))
    out: dict[str, set[str]] = {}
    for path, tree in trees.items():
        for name in reads(tree):
            out.setdefault(name, set()).add(path.name)
    return out


def test_every_variable_the_hook_reads_is_sorted(found):
    # A name taken from a variable: dropped or copied, never a decision.
    loops = found.pop("?", set())
    assert loops <= UNNAMED
    unsorted = {n: files for n, files in found.items()
                if n not in PINNED and n not in NOT_FROM_A_PROJECT and n not in HARMLESS
                and not n.startswith(tuple(HARMLESS_PREFIX))}
    assert unsorted == {}
    assert {"HOME", "XDG_RUNTIME_DIR", "CLAUDE_DTACH_SESSION", "TMPDIR"} <= set(found)


#: Files that read a name held in a variable, looked at by hand:
#: config.py copies its config file's names; notify_hook.py drops OpenSSL's;
#: _test_guard_win.py (Windows) only keeps tests out of the real home.
UNNAMED = {"config.py", "notify_hook.py", "_test_guard_win.py"}


@pytest.mark.parametrize("code,want", [
    ('import os\nx = os.environ["A_B"]', {"A_B"}), ('os.environ.get("A_B", "")', {"A_B"}),
    ('os.getenv("A_B")', {"A_B"}), ('K = "A_B"\nos.environ.get(K)', {"A_B"}),
    ('"A_B" in os.environ', {"A_B"}), ('os.path.expanduser(x)', {"HOME"}), ('Path.home()', {"HOME"}),
    ('(os.environ if env is None else env).get("A_B")', {"A_B"}), ('os.environ.get(f(x))', {"?"}),
    ('settings.get("A_B")', set())])
def test_the_look_sees_every_form(code, want):
    assert reads(ast.parse(code)) == want
