"""What a plain `pip install aipager` actually gets you.

Read from `pyproject.toml`, deliberately, NOT from
`importlib.metadata.requires("aipager")`: the dev venv here carries
metadata for a *different, older* aipager (0.4.4 at the time of
writing) than the source tree under test, so a metadata-based assertion
would quietly describe something else entirely — the exact "passes for
reasons unrelated to its name" trap this project has hit repeatedly.
pyproject.toml is the source of truth for what a fresh install resolves.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

if sys.version_info < (3, 11):          # pragma: no cover - 3.10 CI job only
    # `tomllib` is stdlib only from 3.11, and this project supports 3.10
    # (`requires-python = ">=3.10"`), so on the 3.10 matrix job the bare
    # import below is a COLLECTION error — it fails the whole job before
    # any test runs, not just this file. Everything asserted here is a
    # property of pyproject.toml and cannot vary by interpreter, so the
    # 3.11+ jobs cover it fully. Adding `tomli` as a dev dependency just
    # to read a static file on one interpreter is not worth the pin.
    pytest.skip("tomllib requires Python 3.11+; covered by the 3.11+ jobs",
                allow_module_level=True)

import tomllib

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"


def _project() -> dict:
    return tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]


def test_aiohttp_is_a_base_dependency():
    """The Mini App must work from a plain install.

    As an opt-in extra, `pip install aipager` + `aipager miniapp enable`
    produced a Mini App that could never start, with the real reason
    only in a daemon log. It caught the person who wrote the surrounding
    code, which is the strongest argument that the extra was a trap.
    """
    deps = " ".join(_project()["dependencies"])
    assert "aiohttp" in deps, f"aiohttp is not a base dependency: {deps}"


def test_the_miniapp_extra_still_exists_and_is_empty():
    """`aipager[miniapp]` appears in this repo's docs and CHANGELOG, in
    released error messages, and in users' shell history. Deleting the
    extra would make every one of those fail with "unknown extra", so it
    stays as an empty compatibility alias that installs the same thing.
    """
    extras = _project()["optional-dependencies"]
    assert "miniapp" in extras, (
        "removing the extra breaks every documented `aipager[miniapp]` "
        "install command for no benefit")
    assert extras["miniapp"] == [], (
        f"the alias must resolve to nothing now that aiohttp is a base "
        f"dependency, or it will pin a second copy: {extras['miniapp']}")


def test_the_voice_extra_is_untouched():
    """Voice stays opt-in — faster-whisper drags in ~200 MB, which is a
    genuinely different order of cost from aiohttp's ~10 MB."""
    extras = _project()["optional-dependencies"]
    assert any("faster-whisper" in d for d in extras.get("voice", [])), (
        "the voice extra should still carry faster-whisper")


# ---- downstream packaging must not drift from pyproject ------------------
#
# `packaging/aur/PKGBUILD` and `flake.nix` hand-maintain their own dependency
# lists. Nothing links them to pyproject.toml, so a dependency added there is
# simply absent for Arch and Nix users — which is how moving aiohttp into the
# base deps would have shipped an aipager whose Mini App silently cannot start
# for exactly those users. Found in review, not by any test.

PKGBUILD = PYPROJECT.parent / "packaging" / "aur" / "PKGBUILD"
FLAKE = PYPROJECT.parent / "flake.nix"

# pyproject name -> (name in PKGBUILD, name in flake.nix)
_DOWNSTREAM_NAMES = {
    "python-telegram-bot": ("python-telegram-bot", "python-telegram-bot"),
    "httpx": ("python-httpx", "httpx"),
    "dtach-bin": ("dtach", None),          # nix wires dtach separately
    "rich": ("python-rich", "rich"),
    "questionary": ("python-questionary", "questionary"),
    "PyYAML": ("python-yaml", "pyyaml"),
    "aiohttp": ("python-aiohttp", "aiohttp"),
}

# Dependencies knowingly absent downstream today. Each entry is a real gap,
# recorded rather than hidden so the drift test can still protect everything
# else. Shrink this list; do not grow it.
# (file, downstream name) pairs the drift test tolerates. Empty since
# roadmap 8.9 closed the last three (python-yaml / python-httpx in the
# PKGBUILD, httpx in the flake); add to it only with a reason, and shrink
# it again as soon as that reason is gone.
_KNOWN_GAPS: set[tuple[str, str]] = set()


def _base_names() -> list[str]:
    out = []
    for spec in _project()["dependencies"]:
        name = spec.split(">=")[0].split("[")[0].split("<")[0].strip()
        out.append(name)
    return out


def test_every_base_dependency_appears_in_the_aur_pkgbuild():
    text = PKGBUILD.read_text(encoding="utf-8")
    missing = []
    for name in _base_names():
        arch = _DOWNSTREAM_NAMES.get(name, (None, None))[0]
        if arch is None or ("PKGBUILD", arch) in _KNOWN_GAPS:
            continue
        if arch not in text:
            missing.append(f"{name} -> {arch}")
    assert not missing, (
        "PKGBUILD's hand-maintained depends=() has drifted from "
        f"pyproject.toml; Arch users would not get: {missing}")


def _flake_runtime_deps() -> str:
    """Just the `dependencies = with python.pkgs; [ ... ]` block.

    Deliberately NOT a whole-file search. flake.nix lists most of the
    same packages twice — once as the application's runtime
    dependencies and once in the devShell — so matching anywhere in the
    file means dropping a package from the runtime list still "passes"
    on the strength of the devShell copy. Proved in review by doing
    exactly that.
    """
    text = FLAKE.read_text(encoding="utf-8")
    marker = "dependencies = with python.pkgs; ["
    start = text.index(marker) + len(marker)
    return text[start:text.index("]", start)]


def test_every_base_dependency_appears_in_the_nix_flake():
    text = _flake_runtime_deps()
    missing = []
    for name in _base_names():
        nix = _DOWNSTREAM_NAMES.get(name, (None, None))[1]
        if nix is None or ("flake.nix", nix) in _KNOWN_GAPS:
            continue
        if nix not in text:
            missing.append(f"{name} -> {nix}")
    assert not missing, (
        "flake.nix's hand-maintained dependency list has drifted from "
        f"pyproject.toml; Nix users would not get: {missing}")


def test_every_base_dependency_has_a_downstream_mapping():
    """A new dependency with no entry here would slip past both checks
    above without anyone noticing."""
    unmapped = [n for n in _base_names() if n not in _DOWNSTREAM_NAMES]
    assert not unmapped, (
        f"add these to _DOWNSTREAM_NAMES (and to PKGBUILD/flake.nix): {unmapped}")


def test_the_voice_extra_keeps_pyav_below_19():
    """PyAV 19 removed ``av.open``'s ``metadata_errors`` argument, which
    faster-whisper (1.2.1, the latest on 2026-10-12) still passes: a fresh
    ``aipager[voice]`` install failed every transcription with "open() got
    an unexpected keyword argument 'metadata_errors'". 18.1.0 accepts it."""
    from packaging.requirements import Requirement
    from packaging.version import Version

    voice = [Requirement(r) for r in _project()["optional-dependencies"]["voice"]]
    av = [r for r in voice if r.name.lower() == "av"]
    assert len(av) == 1, "the voice extra must pin av itself"
    spec = av[0].specifier
    assert not spec.contains(Version("19.0.0"), prereleases=True)
    assert not spec.contains(Version("19.0.1"))
    assert spec.contains(Version("18.1.0")), "the cap must still allow a working av"
    assert any(r.name == "faster-whisper" for r in voice)


def _ptb_specifier(requirements):
    from packaging.requirements import Requirement

    found = [r for r in map(Requirement, requirements)
             if r.name == "python-telegram-bot"]
    assert len(found) == 1, requirements
    return found[0].specifier


def _snap_requirements() -> list[str]:
    import yaml

    snap = PYPROJECT.parent / "packaging" / "snap" / "snapcraft.yaml"
    parts = yaml.safe_load(snap.read_text(encoding="utf-8"))["parts"]
    return parts["aipager"]["python-packages"]


@pytest.mark.parametrize("source", ["pyproject", "snap"])
def test_the_telegram_library_range_holds_only_versions_that_work(source):
    """python-telegram-bot 23 removes things (its milestone was due on
    2026-12-25). Uncapped, every new install takes it on release day,
    whether aipager works with it or not. 22.6 has no
    ``InlineKeyboardButton(style=...)``, and an upgrade keeps an installed
    library that still fits the range."""
    from packaging.version import Version

    spec = _ptb_specifier(_project()["dependencies"] if source == "pyproject"
                          else _snap_requirements())
    for tried in ("20.8", "22.6", "23.0", "23.1", "24.0"):
        assert not spec.contains(Version(tried)), tried
    for works in ("22.7", "22.8", "22.99"):
        assert spec.contains(Version(works)), works


def test_the_aur_package_states_the_same_telegram_library_range():
    """pacman checks only the PKGBUILD's own list, never pyproject.toml,
    and .SRCINFO is what the AUR reads."""
    wanted = {str(s) for s in _ptb_specifier(_project()["dependencies"])}
    assert len(wanted) == 2
    for name, line in (("PKGBUILD", "  'python-telegram-bot{}'"),
                       (".SRCINFO", "\tdepends = python-telegram-bot{}")):
        lines = (PKGBUILD.parent / name).read_text(encoding="utf-8").splitlines()
        stated = [ln for ln in lines if "python-telegram-bot" in ln
                  and not ln.lstrip().startswith("#")]
        assert sorted(stated) == sorted(line.format(s) for s in wanted), name


def test_the_in_app_voice_install_asks_for_what_the_voice_extra_asks_for():
    """The Install voice button pip-installs ``install_source._EXTRA_PACKAGES``
    for Homebrew, editable, pip-user and unknown installs (no extras there).
    It must ask for exactly the voice extra's requirements, or those
    installs miss a cap such as ``av<19`` (2026-10-12)."""
    from aipager import install_source

    assert install_source._EXTRA_PACKAGES["voice"] == _project()["optional-dependencies"]["voice"]
