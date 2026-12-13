"""Black-box: the hard requirements on bytes, and the docs (phase 5 items 6 and 7;
design.md "Success criteria").

- English output byte-identical for existing English chats: every entry of
  ``tests/golden/english_surfaces.json`` present at the phase base (6a11b78)
  is unchanged and only the three new surfaces are added;
  ``miniapp_page_english.json`` and ``miniapp_css_ltr.json`` are unchanged.
- Everything Claude reads byte-identical: ``claude_facing.json`` and
  ``safety_reasons.json`` are unchanged.
- Item 6: the docs sections exist; CHANGELOG [1.1.0] has one
  multilingual Added bullet, plain words, no em dash, no stale sentence, and
  the phrases tests pin.

The golden comparisons need the phase base commit; they skip where the
checkout does not have it (a shallow clone).
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from aipager.i18n import locales
from tests.neutral_names import as_renamed
from tests.i18n_surfaces import (
    AGENTS_TREE_CARD_SURFACES,
    JOB_WAIT_SURFACES,
    without_job_wait,
    AGENTS_TREE_NEW_SURFACES,
    APPEARANCE_NEW_SURFACES,
    BG_JOBS_PAGE_SCREENS,
    APPEARANCE_SURFACES,
    MODE_LABEL_SURFACES,
    NO_KEYBOARD_APP_SURFACES,
    RESTART_NOW_NEW_SURFACES,
    SESSION_PAGE_SETTINGS_PAGE_SCREENS,
    THREE_MODES_NEW_SURFACES,
    THREE_MODES_PAGE_SCREENS,
    UPDATES_CARD_PAGE_SCREENS,
    THREE_MODES_SURFACES,
    with_keyboard_app_removed,
    without_appearance_row,
    without_clear_rows,
    without_model_effort_rows,
    without_model_effort_page,
    without_card_divider,
    with_agent_calls_folded,
    CARD_FOLD_TAIL_SURFACES,
    updates_card_change_only,
    without_appearance_section,
    without_mode_labels,
    without_model_rows,
)

REPO = Path(__file__).resolve().parents[3]
BASE = "6a11b78"
NEW_SURFACES = {"language.offer", "language.first_contact", "bot.descriptions"}
LAUNCHED = ("es", "ru", "pt-BR", "zh-Hans", "fr", "de", "ko", "ar", "id", "uk", "it", "tr",
            "fa", "vi")
EM_DASH = "\u2014"
BIDI = re.compile("[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def at_base(rel):
    try:
        res = subprocess.run(["git", "-C", str(REPO), "show", f"{BASE}:{rel}"],
                             capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("git is not available")
    if res.returncode != 0:
        pytest.skip(f"the phase base {BASE} is not in this checkout")
    # The example owner's handle was renamed after the base: compare with
    # the base as renamed, byte-exact on everything else.
    return as_renamed(res.stdout)


def now(rel):
    return (REPO / rel).read_bytes()


# ---- Claude-facing and English goldens ---------------------------------------------------

#: Goldens that list the model rows: the aliases-only list (2026-11-09)
#: changed those rows and nothing else (``without_model_rows``).
MODEL_ROW_GOLDENS = {"tests/golden/claude_facing.json",
                     "tests/integration/multilingual-phase-4/base_english.json"}


def _same_but_model_rows(rel):
    if rel not in MODEL_ROW_GOLDENS:
        return now(rel) == at_base(rel)
    return (without_model_rows(json.loads(now(rel)))
            == without_model_rows(json.loads(at_base(rel))))


@pytest.mark.parametrize("rel", ["tests/golden/claude_facing.json",
                                 "tests/golden/safety_reasons.json"])
def test_what_claude_reads_is_byte_identical(rel):
    assert _same_but_model_rows(rel)


@pytest.mark.parametrize("rel", ["tests/integration/multilingual-phase-4/base_english.json",
                                 "tests/integration/multilingual-phase-4/base_page_english.json"])
def test_the_english_mini_app_goldens_are_byte_identical(rel):
    assert _same_but_model_rows(rel)


#: CSS rules a later feature changed on purpose: the folder picker's
#: Create folder became a text button under the name field (operator,
#: 2026-10-12), so the "+" inside the field and its padding went.
CREATE_FOLDER_CSS = {".prefix-input", ".prefix-go", ".prefix-go:disabled",
                     ".primary.tonal", ".reveal-action", ".reveal-note.is-live:empty"}


#: The tab bar always has three tabs since the Usage tab shows to everyone
#: (2026-11-30): the tab's base size is the three-tab 14px, where 15px was
#: the two-tab size. Only that one value of that one rule.
TAB_SIZE_CSS = ("", ".tabbar-btn", "font-size", "15px", "14px")


def _tab_size_as_base(rows):
    ctx, sel, prop, old, new = TAB_SIZE_CSS
    return [[c, s, [[k, old if (c, s, k, v) == (ctx, sel, prop, new) else v] for k, v in props]]
            for c, s, props in rows]


def test_the_english_css_changed_only_where_create_folder_did():
    rel = "tests/golden/miniapp_css_ltr.json"
    base, cur = json.loads(at_base(rel)), _tab_size_as_base(json.loads(now(rel)))
    assert [r for r in base if r[1] not in CREATE_FOLDER_CSS] == \
        [r for r in cur if r[1] not in CREATE_FOLDER_CSS]


def test_the_tab_size_is_the_one_tab_bar_change():
    """Guard the allowance above: the golden's base tab rule (the first
    of that selector) holds the 14px."""
    ctx, sel, prop, _old, new = TAB_SIZE_CSS
    rows = json.loads(now("tests/golden/miniapp_css_ltr.json"))
    assert [dict(p).get(prop) for c, s, p in rows if (c, s) == (ctx, sel)][0] == new


#: Page screens that show the folder picker: its "+" (read out as "Create
#: this folder") became the visible text button "Create folder" (2026-10-12).
CREATE_FOLDER_PAGE_SCREENS = {"new.folder", "new.folder_busy", "new.folder_failed",
                              "new.folder_forbidden", "new.folder_refused",
                              "new.folder_unreachable", "new.full"}


def without_usage_tab(items: list) -> list:
    """*items* without the tab bar's "Usage" and "Artifacts": Usage shows
    to everyone from the first paint since 2026-11-30, between Sessions
    (and its count) and Settings, and Artifacts since 2026-12-13, between
    Sessions and Usage, so every screen with the tab bar gained both."""
    out = list(items)
    for tab in ("Artifacts", "Usage"):
        if "@aria-label=Sections" in out:
            start = out.index("@aria-label=Sections")
            for i in range(start, min(start + 6, len(out))):
                if out[i] == tab:
                    del out[i]
                    break
    return out


def test_the_english_page_changed_only_where_three_modes_did():
    """The page golden: the three permission modes (2026-10-11) changed
    the screens with a mode on them, Create folder (2026-10-12) the folder
    picker's, the quiet Updates card (2026-10-15) the Settings tab's, the
    Appearance section (2026-10-15) was added to the Settings tab, Claude
    Code background jobs (2026-10-24) added their own screens, the Usage
    tab (2026-11-30) joined every tab bar, the session page settings
    redesign (2026-12-07) changed the session page's screens, and nothing
    else."""
    rel = "tests/golden/miniapp_page_english.json"
    base, cur = json.loads(at_base(rel)), json.loads(now(rel))
    old = {s[0]: s for s in base["screens"]}
    # Model and effort (2026-11-28) added an Effort control to the new
    # session form and a New sessions section to Settings, and only those.
    new = {s[0]: [s[0], without_usage_tab(
               without_appearance_section(without_model_effort_page(s[1])))]
           for s in cur["screens"]}
    changed = {k for k in set(old) | set(new) if old.get(k) != new.get(k)}
    allowed = (THREE_MODES_PAGE_SCREENS | CREATE_FOLDER_PAGE_SCREENS
               | UPDATES_CARD_PAGE_SCREENS | BG_JOBS_PAGE_SCREENS
               | SESSION_PAGE_SETTINGS_PAGE_SCREENS)
    assert changed <= allowed, sorted(changed - allowed)
    # The background screens are new: none was there before.
    assert not BG_JOBS_PAGE_SCREENS & set(old)
    for k in changed & UPDATES_CARD_PAGE_SCREENS:
        assert updates_card_change_only(old[k][1], new[k][1]), k
    cur = dict(cur, no_init=without_usage_tab(cur["no_init"]))
    assert {k: v for k, v in base.items() if k not in ("screens", "calls")} == \
        {k: v for k, v in cur.items() if k not in ("screens", "calls")}


def _surfaces(raw):
    return json.loads(raw.decode("utf-8"))


#: Surfaces a later feature changed on purpose: the line under an answer
#: became a live status block (Claude Code style), and the language list
#: dropped its "(beta)" marks (operator, 2026-10-10).
CHANGED_SINCE = {"agents_line", "language.list"}


def test_every_english_surface_of_the_base_is_unchanged():
    rel = "tests/golden/english_surfaces.json"
    # The aliases-only model list (2026-11-09) changed the model rows,
    # and only those.
    base = without_model_rows(_surfaces(at_base(rel)))
    # A live session's ⋮ menu gained a Clear conversation row
    # (2026-11-13), and only that.
    # Model and effort (2026-11-28) added its menu rows, `/` entries and
    # New sessions effort line, and only those.
    cur = without_model_effort_rows(without_clear_rows(without_model_rows(_surfaces(now(rel)))))
    kept = {k: v for k, v in base.items()
            if k not in CHANGED_SINCE | MODE_LABEL_SURFACES | THREE_MODES_SURFACES
            | NO_KEYBOARD_APP_SURFACES | AGENTS_TREE_CARD_SURFACES | APPEARANCE_SURFACES
            | JOB_WAIT_SURFACES}
    assert {k: cur.get(k) for k in kept} == kept
    # The main keyboard lost its App button (2026-10-12), and only that.
    for k in NO_KEYBOARD_APP_SURFACES:
        assert cur[k] == with_keyboard_app_removed(base[k]), k
    # The card got a divider above its status line (2026-10-14), and only
    # that.
    for k in AGENTS_TREE_CARD_SURFACES & set(base):
        # ...and (2026-10-24) an agent's three calls show plain where they
        # were folded, so the card never ends with a fold; only that.
        got = (with_agent_calls_folded(cur[k]) if k in CARD_FOLD_TAIL_SURFACES
               else cur[k])
        # ...and (roadmap 8.121) the waiting line's new words, only that.
        got = without_job_wait(k, got)
        assert without_card_divider(got) == base[k], k
    # A session waiting for its agents (roadmap 8.121) changed these by
    # its new words and renders only.
    for k in JOB_WAIT_SURFACES - AGENTS_TREE_CARD_SURFACES - MODE_LABEL_SURFACES:
        assert cur[k] != base[k], k
        assert without_job_wait(k, cur[k]) == base[k], k
    # The settings menus got a "🎨 Appearance" row (2026-10-15), and only
    # that.
    for k in APPEARANCE_SURFACES:
        assert cur[k] != base[k], k
        assert without_appearance_row(cur[k]) == base[k], k
    # Each exemption is real: the surface did change, and still exists.
    assert all(k in base and k in cur and cur[k] != base[k] for k in CHANGED_SINCE)
    # The mode label surfaces changed by the mode labels (2026-10-10) and
    # by nothing else.
    for k in MODE_LABEL_SURFACES - THREE_MODES_SURFACES:
        assert cur[k] != base[k], k
        assert (without_mode_labels(without_job_wait(k, cur[k]))
                == without_mode_labels(base[k])), k


def test_the_english_surfaces_only_gain_the_three_new_ones():
    rel = "tests/golden/english_surfaces.json"
    base, cur = _surfaces(at_base(rel)), _surfaces(now(rel))
    # Later features added their own (the three modes, Restart now, the
    # agents tree, Appearance).
    assert set(cur) - set(base) == (NEW_SURFACES | THREE_MODES_NEW_SURFACES
                                    | RESTART_NOW_NEW_SURFACES | AGENTS_TREE_NEW_SURFACES
                                    | APPEARANCE_NEW_SURFACES)


def test_no_english_surface_was_removed():
    rel = "tests/golden/english_surfaces.json"
    base, cur = _surfaces(at_base(rel)), _surfaces(now(rel))
    assert set(base) - set(cur) == set()


# ---- CHANGELOG -------------------------------------------------------------------------------

def unreleased():
    """The release the multilingual work shipped in (it was [Unreleased])."""
    text = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    start = text.index("## [1.1.0]")
    end = text.find("\n## [", start + 1)
    return text[start:end if end != -1 else None]


def added_section():
    u = unreleased()
    start = u.index("### Added")
    end = u.find("\n### ", start + 1)
    return u[start:end if end != -1 else None]


def multilingual_bullets():
    tops = re.split(r"\n(?=- )", added_section())
    def about_languages(bullet):
        title = re.match(r"- \*\*(.*?)\*\*", bullet)
        return "فارسی" in bullet or bool(title and "language" in title.group(1).lower())
    return [b for b in tops if b.startswith("- ") and about_languages(b)]


def test_the_changelog_has_one_multilingual_added_bullet():
    assert len(multilingual_bullets()) == 1


def test_the_multilingual_bullet_has_no_em_dash():
    assert EM_DASH not in multilingual_bullets()[0]


@pytest.mark.parametrize("stale", [
    "does not switch a chat by itself",
    "every chat stays English until someone chooses",
    "a plain-ASCII word other than Auto and Ask could hide a session",
])
def test_the_changelog_has_no_stale_sentence(stale):
    assert stale.lower() not in unreleased().lower()


@pytest.mark.parametrize("phrase", ["safety blocks", "Keep English", "/language",
                                    "Automatic"])
def test_the_multilingual_bullet_keeps_the_pinned_facts(phrase):
    assert phrase in multilingual_bullets()[0]


@pytest.mark.parametrize("code", LAUNCHED)
def test_the_changelog_names_every_language_in_its_own_name(code):
    assert locales.LOCALES[code].endonym in multilingual_bullets()[0]


def test_the_changelog_mentions_the_mode_word_rule():
    assert "/mode demander" in multilingual_bullets()[0]


def test_the_changelog_mentions_the_bot_description():
    assert "BotFather" in multilingual_bullets()[0]


# ---- docs --------------------------------------------------------------------------------------

def doc(name):
    return (REPO / name).read_text(encoding="utf-8")


def section(text, heading):
    start = text.index(heading)
    nxt = re.search(r"\n#{1,2} ", text[start + len(heading):])
    return text[start:start + len(heading) + nxt.start()] if nxt else text[start:]


def test_commands_has_a_languages_section():
    assert re.search(r"^## Languages\s*$", doc("docs/commands.md"), re.M)


@pytest.mark.parametrize("needle", ["/language", "Automatic", "admin", "Claude",
                                    "/mode"])
def test_the_languages_section_covers(needle):
    assert needle in section(doc("docs/commands.md"), "## Languages")


@pytest.mark.parametrize("stale", ["does not switch", "never switches a chat by itself"])
def test_commands_no_longer_says_aipager_does_not_switch(stale):
    assert stale not in doc("docs/commands.md")


def test_groups_has_a_language_paragraph_naming_the_admin():
    text = doc("docs/groups.md")
    i = text.index("Language")
    assert "admin" in text[i:i + 1500]


@pytest.mark.parametrize("heading", ["A chat is in the wrong language",
                                     "Right-to-left text looks wrong",
                                     "A translated keyboard word does nothing in another chat"])
def test_troubleshooting_has_the_language_entries(heading):
    assert re.search(rf"^#+ {re.escape(heading)}\s*$", doc("docs/troubleshooting.md"), re.M)


def _readme_language_lines():
    return [ln for ln in doc("README.md").splitlines()
            if all(locales.LOCALES[c].endonym in ln for c in LAUNCHED)]


def test_the_readme_lists_all_languages_on_one_line():
    # The feature line names every language on one line, and the "Read this
    # in" row under the title links every translated README; nothing else
    # repeats the list.
    lines = _readme_language_lines()
    assert len(lines) == 2
    (row,) = [ln for ln in lines if ln.startswith("**Read this in:**")]
    assert [ln for ln in lines if ln.startswith("- Speaks English")]
    assert [c for c in LAUNCHED if f"/docs/i18n/{c})" not in row] == []


def test_the_readme_languages_line_says_no_beta():
    # No "(beta)" anywhere a user reads the language list (operator, 2026-10-10).
    lines = _readme_language_lines()
    assert lines
    assert [ln for ln in lines if "beta" in ln.lower()] == []


@pytest.mark.parametrize("rel", ["README.md", "docs/commands.md", "CHANGELOG.md"])
def test_no_doc_promises_a_beta_mark(rel):
    assert "(beta)" not in doc(rel)


def test_every_doc_listing_the_state_files_lists_languages_json():
    pages = [p for p in (REPO / "docs").glob("*.md")
             if "~/.local/state/aipager/reports.json" in p.read_text(encoding="utf-8")
             and "|" in p.read_text(encoding="utf-8")]
    missing = [p.name for p in pages
               if "languages.json" not in p.read_text(encoding="utf-8")]
    assert missing == []


@pytest.mark.parametrize("name", ["CHANGELOG.md", "README.md", "docs/commands.md",
                                  "docs/groups.md", "docs/troubleshooting.md"])
def test_no_raw_bidi_control_in_the_docs(name):
    assert not BIDI.search(doc(name))


@pytest.mark.parametrize("name", ["docs/commands.md", "docs/groups.md"])
def test_no_em_dash_in_the_new_language_docs(name):
    text = doc(name)
    part = section(text, "## Languages") if name.endswith("commands.md") else \
        text[text.index("Language"):text.index("Language") + 1500]
    assert EM_DASH not in part


def test_no_raw_bidi_control_in_these_tests():
    here = Path(__file__).parent
    hits = [p.name for p in here.glob("*.py") if BIDI.search(p.read_text(encoding="utf-8"))]
    assert hits == []
