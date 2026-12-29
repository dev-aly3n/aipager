"""aipager.claude_mods at a launch: an installed plugin of a marketplace that
is a folder or a file on this machine is read by Claude Code from that
folder, not from its installed copy (measured with Claude Code 2.1.358,
release harness test_79 and test_81; released 1.10.8 ran a command it had
refused when a module was put there after the install). Its folder is
looked at too, so a mod there is switched off by name."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from aipager import claude_mods

MOD = {"modules": ["./register.js"]}
PLAIN = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "/x/y"}]}]}}


def _json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def _plugin(root: Path, hooks, name="modal"):
    _json(root / ".claude-plugin" / "plugin.json", {"name": name})
    _json(root / "hooks" / "hooks.json", hooks)
    return root


@pytest.fixture
def place(tmp_path):
    """A config folder, a project, a marketplace folder with plugin
    ``modal`` installed from it (its installed copy plain)."""
    home = tmp_path / "cfg"
    project = tmp_path / "work" / "app"
    project.mkdir(parents=True)
    market = tmp_path / "market"
    _json(market / ".claude-plugin" / "marketplace.json", {
        "name": "team", "owner": {"name": "x"},
        "plugins": [{"name": "modal", "source": "./modal", "description": "d"}]})
    copy = _plugin(tmp_path / "cache" / "modal", PLAIN)

    def install(*, source="directory", rel="./modal", where=market):
        rec = {"scope": "user", "installPath": str(copy),
               "entryDeclarations": {"strict": True, **({"relativeSource": rel} if rel else {})}}
        _json(home / "plugins" / "installed_plugins.json",
              {"version": 2, "plugins": {"modal@team": [rec]}})
        path = str(market / ".claude-plugin" / "marketplace.json") if source == "file" \
            else str(market)
        _json(home / "plugins" / "known_marketplaces.json", {"team": {
            "source": {"source": source, "path": path}, "installLocation": str(where)}})

    def off():
        return claude_mods.switched_off((), [home], cwd=str(project))
    return type("P", (), {"home": home, "market": market, "copy": copy,
                          "install": staticmethod(install), "off": staticmethod(off)})


@pytest.mark.parametrize("source", ["directory", "file"])
def test_a_mod_in_the_marketplace_folder_is_switched_off(place, source):
    _plugin(place.market / "modal", MOD)
    place.install(source=source)
    assert place.off() == {"modal@team": False}


def test_an_install_without_its_relative_path_is_read_from_the_marketplace_file(place):
    _plugin(place.market / "modal", MOD)
    place.install(rel=None)
    assert place.off() == {"modal@team": False}


@pytest.mark.parametrize("source", ["directory", "file"])
def test_a_plain_plugin_there_stays_on(place, source):
    _plugin(place.market / "modal", PLAIN)
    place.install(source=source)
    assert place.off() == {}


@pytest.mark.parametrize("source,root,where,off", [
    ("modal", "./plugins", "plugins/modal", True),     # a bare name: under pluginRoot
    ("./modal", "./plugins", "modal", True),           # ./ : the marketplace's folder
    ("./modal", "./plugins", "plugins/modal", False),  # ...never under pluginRoot
    ("modal", None, "modal", False),                   # bare without pluginRoot: refused
], ids=["bare", "dotted", "dotted-not-root", "bare-no-root"])
def test_an_install_without_its_relative_path_follows_plugin_root(place, source, root, where,
                                                                   off):
    """Measured (release harness test_82): a bare source is read under
    ``metadata.pluginRoot``, a ``./`` one from the marketplace's folder."""
    listing = place.market / ".claude-plugin" / "marketplace.json"
    data = json.loads(listing.read_text())
    data["plugins"][0]["source"] = source
    if root:
        data["metadata"] = {"pluginRoot": root}
    listing.write_text(json.dumps(data))
    _plugin(place.market / where, MOD)
    place.install(rel=None)
    assert place.off() == ({"modal@team": False} if off else {})


def test_a_marketplace_folder_that_is_gone_keeps_the_copy(place, tmp_path):
    place.install(where=tmp_path / "gone")
    assert place.off() == {}


def test_a_marketplace_fetched_from_elsewhere_is_read_from_its_copy(place):
    """A git or URL marketplace: Claude Code runs the installed copy."""
    _plugin(place.market / "modal", MOD)
    place.install(source="github")
    assert place.off() == {}


def test_a_marketplace_folder_that_is_not_an_absolute_path_counts_as_a_mod(
        place, monkeypatch, tmp_path):
    """Claude Code always records an absolute one (measured); where it would
    read from otherwise is not known, so the plugin is switched off even
    when a plain plugin lies where the relative path happens to lead."""
    monkeypatch.chdir(tmp_path)
    _plugin(place.market / "modal", PLAIN)
    place.install(where=Path("market"))
    assert place.off() == {"modal@team": False}
