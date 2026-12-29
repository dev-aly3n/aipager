"""No test may take conftest's redirects of the real home away.

``monkeypatch`` is one object for the test and every fixture of it, so
``monkeypatch.undo()`` also undoes the redirects, and the clean-up after the
test then works on the operator's live files. On 2026-12-29 that deleted the
running daemon's flood state. A test that must undo something early uses a
patcher of its own (``pytest.MonkeyPatch.context()``)."""

import ast
import os
from pathlib import Path

import pytest

from aipager import _test_guard
from aipager.bot import flood, flood_state

TESTS = Path(__file__).parent


def _undoes_the_shared_one(tree: ast.AST) -> list[int]:
    return [n.lineno for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr == "undo" and isinstance(n.func.value, ast.Name)
            and n.func.value.id == "monkeypatch"]


def test_no_test_undoes_the_shared_monkeypatch():
    found = [f"{p.relative_to(TESTS)}:{line}" for p in sorted(TESTS.rglob("*.py"))
             for line in _undoes_the_shared_one(ast.parse(p.read_text(encoding="utf-8")))]
    assert found == []


def test_the_look_finds_one():
    assert _undoes_the_shared_one(ast.parse("def t(monkeypatch):\n    monkeypatch.undo()")) == [2]


def test_forgetting_the_flood_state_never_touches_the_real_home(real_home_refusals_expected):
    real = Path(_test_guard._real_home()) / ".claude" / "aipager-no-such-file-test.json"
    with pytest.raises(_test_guard.RealHomeWriteError):
        flood_state.clear(path=real)


def test_the_clean_up_works_on_the_moved_flood_files(tmp_path):
    """A test that reloads ``aipager.config`` puts the real paths back;
    conftest's clean-up after it moves them again first
    (``tests/test_miniapp_config_v3.py`` reloads, and would fail in its
    clean-up without that)."""
    from tests.conftest import flood_files, flood_files_at
    live = {name: str(tmp_path / f"live-{name}") for name in flood_files()}
    for path in live.values():
        Path(path).write_text("{}", encoding="utf-8")
    moved = flood_files()
    assert not set(moved.values()) & set(live.values())
    with flood_files_at(live):
        with flood_files_at(moved):
            flood.MUTE.clear()
            flood_state.clear()
    assert all(os.path.exists(path) for path in live.values())
