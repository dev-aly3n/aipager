"""The two additive detail fields: ``can_act`` and ``controls_reason``
(entrypoints.md "HTTP routes" and "Exported functions"; design.md success
criterion "Gone, unknown or background session: ... the server's reason
sentence"). Pure server functions, no browser."""

from __future__ import annotations

import pytest

from aipager import i18n
from aipager.i18n import locales
from aipager.miniapp.sessions import controls_reason, session_detail
from aipager.miniapp import ui_text

from .conftest import _session, bare
from aipager.state import Status

GONE = "Session isn't running."
UNKNOWN = "aipager hasn't seen this session's state yet - try again in a moment."


def parked(label):
    return f"Bring {label} back from Claude Code's background first."


# ---- controls_reason per status (equivalence classes) ----

@pytest.mark.parametrize("status", ["idle", "busy", "tasks", "waiting"])
def test_live_statuses_have_no_controls_reason(status):
    assert controls_reason(status, parked=False, label="web") is None


def test_gone_reason_says_the_session_is_not_running():
    assert controls_reason("gone", parked=False, label="web") == GONE


def test_background_reason_names_the_session():
    assert controls_reason("background", parked=True, label="web") == parked("web")


def test_parked_waiting_reason_is_the_background_sentence():
    assert controls_reason("waiting", parked=True, label="web") == parked("web")


def test_unknown_reason_is_the_not_seen_yet_sentence():
    assert controls_reason("unknown", parked=False, label="web") == UNKNOWN


@pytest.mark.parametrize("status", ["interactive", "", "something-new"])
def test_any_other_status_falls_back_to_the_unknown_sentence(status):
    """design.md: "unknown or anything else"."""
    assert controls_reason(status, parked=False, label="web") == UNKNOWN


def test_background_reason_carries_the_given_label():
    """Boundary: the label is the session's, not a fixed word."""
    assert "api-2" in controls_reason("background", parked=True, label="api-2")


# ---- in the viewer's language ----

@pytest.mark.parametrize("status,is_parked", [("gone", False), ("background", True),
                                               ("unknown", False)])
def test_reason_is_translated_for_a_persian_viewer(status, is_parked):
    en = controls_reason(status, parked=is_parked, label="web")
    fa = controls_reason(status, parked=is_parked, label="web", tr=i18n.get("fa"))
    assert fa and bare(fa) != en


def test_persian_background_reason_keeps_the_label():
    fa = controls_reason("background", parked=True, label="web", tr=i18n.get("fa"))
    assert "web" in fa


@pytest.mark.parametrize("status,is_parked", [("idle", False), ("busy", False)])
def test_live_reason_stays_none_in_persian(status, is_parked):
    assert controls_reason(status, parked=is_parked, label="web", tr=i18n.get("fa")) is None


# ---- session_detail carries both fields ----

@pytest.mark.parametrize("flag", [True, False])
def test_detail_can_act_equals_the_argument(flag):
    d = session_detail(_session(), 1000.0, can_act=flag)
    assert d["can_act"] is flag


def test_detail_can_act_defaults_to_true():
    assert session_detail(_session(), 1000.0)["can_act"] is True


def test_idle_detail_has_no_controls_reason():
    assert session_detail(_session(), 1000.0)["controls_reason"] is None


def test_busy_detail_has_no_controls_reason():
    assert session_detail(_session(Status.BUSY), 1000.0)["controls_reason"] is None


def test_gone_detail_carries_the_not_running_reason():
    assert session_detail(_session(Status.GONE), 1000.0)["controls_reason"] == GONE


def test_unknown_detail_carries_the_not_seen_reason():
    assert session_detail(_session(Status.UNKNOWN), 1000.0)["controls_reason"] == UNKNOWN


def test_background_detail_carries_the_bring_back_reason():
    d = session_detail(_session(parked_job="job-1"), 1000.0)
    assert d["controls_reason"] == parked("frontend")


def test_detail_reason_is_in_the_viewers_language():
    fa = i18n.get("fa")
    d = session_detail(_session(Status.GONE), 1000.0, tr=fa)
    assert bare(d["controls_reason"]) == bare(controls_reason("gone", parked=False,
                                                               label="frontend", tr=fa))


def test_read_only_viewer_of_a_gone_session_still_gets_the_flag_false():
    d = session_detail(_session(Status.GONE), 1000.0, can_act=False)
    assert d["can_act"] is False


def test_folder_fact_is_labelled_folder():
    d = session_detail(_session(), 1000.0)
    assert {f["id"]: f["label"] for f in d["facts"]}["cwd"] == "Folder"


# ---- the five new page keys and the five removed ones ----

NEW_KEYS = ["ui.detail.settings", "ui.detail.info", "ui.model.sheet_title",
            "ui.model.warn_body", "ui.model.warn_cheaper"]
REMOVED_KEYS = ["ui.btn.switch_to_ask", "ui.btn.switch_to_auto", "ui.btn.switch_to_full",
                "ui.confirm.rename", "ui.confirm.rename_body"]
LANGS = [code for code in locales.LOCALES if code != "en"]


def _english(key):
    for value in vars(ui_text).values():
        if getattr(value, "key", None) == key:
            return str(value)
    return None


@pytest.mark.parametrize("key", NEW_KEYS)
def test_new_key_exists_in_english(key):
    assert _english(key)


@pytest.mark.parametrize("key", NEW_KEYS)
def test_new_key_has_no_em_dash(key):
    assert "—" not in (_english(key) or "")


@pytest.mark.parametrize("key", REMOVED_KEYS)
def test_removed_key_is_gone_from_the_page_text(key):
    assert _english(key) is None


def test_language_list_has_fourteen_languages():
    assert len(LANGS) == 14


@pytest.mark.parametrize("code", LANGS)
@pytest.mark.parametrize("key", NEW_KEYS)
def test_new_key_is_in_every_catalog(code, key):
    assert bare(ui_text.catalog(code)["strings"].get(key, ""))


# "Info" may be the same word in a language; the sentences may not.
@pytest.mark.parametrize("code", LANGS)
@pytest.mark.parametrize("key", [k for k in NEW_KEYS if k != "ui.detail.info"])
def test_new_sentence_is_translated(code, key):
    assert bare(ui_text.catalog(code)["strings"].get(key, "")) != _english(key)


@pytest.mark.parametrize("code", LANGS)
def test_sheet_title_keeps_its_session_placeholder(code):
    assert "{session}" in ui_text.catalog(code)["strings"]["ui.model.sheet_title"]


@pytest.mark.parametrize("code", LANGS)
@pytest.mark.parametrize("key", REMOVED_KEYS)
def test_removed_key_is_not_served_in_any_catalog(code, key):
    assert key not in ui_text.catalog(code)["strings"]
