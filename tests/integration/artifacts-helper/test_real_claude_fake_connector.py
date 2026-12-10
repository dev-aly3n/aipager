"""The artifacts helper against the REAL installed Claude Code, with a fake
artifacts connector (a local MCP server named claude-artifacts) and a
throwaway HOME outside the operator's home folder, the API pointed at an
unreachable address. Opt-in: AIPAGER_ARTIFACTS_REAL_CLAUDE=1 (it spawns a
real claude). No credential, no network, no real home."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from aipager.artifacts import helper as h
from aipager.artifacts import service as sv

pytestmark = pytest.mark.skipif(
    os.environ.get("AIPAGER_ARTIFACTS_REAL_CLAUDE") != "1",
    reason="spawns the real claude: set AIPAGER_ARTIFACTS_REAL_CLAUDE=1")

HERE = Path(__file__).parent
PAGE = "<!doctype html><html><head><title>p</title></head><body><p>hello</p></body></html>"


@pytest.fixture
def real_claude(tmp_path, monkeypatch):
    claude = shutil.which("claude")
    if claude is None:
        pytest.skip("no claude on PATH")
    home = tmp_path / "home"
    assert not str(home).startswith(str(Path.home())), "the throwaway HOME must be outside ~"
    home.mkdir()
    page = tmp_path / "page.html"
    page.write_text(PAGE, encoding="utf-8")
    mcp = tmp_path / "mcp.json"
    mcp.write_text(json.dumps({"mcpServers": {"claude-artifacts": {
        "command": sys.executable,
        "args": ["-I", str(HERE / "fake_connector.py"), str(page)]}}}))
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "TERM": "dumb",
           "ANTHROPIC_BASE_URL": "http://127.0.0.1:9", "ANTHROPIC_API_KEY": "sk-ant-fake",
           "DISABLE_AUTOUPDATER": "1"}
    monkeypatch.setattr(h, "_create_subprocess_exec", asyncio.create_subprocess_exec)
    monkeypatch.setattr(h, "_killpg", os.killpg)
    monkeypatch.setattr(h, "_launch_env", lambda: env)
    monkeypatch.setattr(h, "_EXTRA_ARGS", ("--mcp-config", str(mcp)))
    monkeypatch.setattr("aipager.usage_refresh._binary", lambda: os.path.realpath(claude))
    helper = h.Helper()
    yield helper
    helper.stop_all()


def test_the_helper_lists_and_reads_through_real_claude_code(real_claude, run_async):
    svc = sv.ArtifactService(real_claude)

    async def _run():
        listing = await svc.listing(fresh=True)
        page = await svc.page("s1")
        again = await svc.page("s1")
        # Let it go on this loop: stdin closed, exit awaited, reaped.
        real_claude.stop()
        await asyncio.gather(*list(real_claude._reapers))
        return listing, page, again

    listing, page, again = run_async(_run())
    assert listing.status == "ok", listing
    assert [i.slug for i in listing.items] == ["s1"]
    assert isinstance(page, sv.Page) and page.html == PAGE.encode()
    assert again is page
