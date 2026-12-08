"""Black-box fixtures for the Mini App session page, edit in place.

The page is the one ``aipager.miniapp.static.index_html`` serves; the
session payloads come from the real ``session_detail`` (with a few
documented fields overridden where a state is hard to reach from a bare
``TrackedSession``), so the rules about who may pick what are the
server's own. ``driver.js`` serves both by request interception in a
headless Chromium (playwright-core), taps the session's tile, and drives
the scenario. All scenarios run in one browser, once per test session;
each test asserts one observation.

Skips where node, playwright-core or Chromium is missing (as
tests/test_miniapp_narrow_layout.py). Point it at a copy with
``AIPAGER_PLAYWRIGHT_CORE`` and ``AIPAGER_CHROMIUM``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from aipager.i18n import locales  # noqa: F401  (the catalog needs the locales loaded)
from aipager.miniapp import ui_text
from aipager.miniapp.sessions import session_detail, session_summary
from aipager.miniapp.static import index_html
from aipager.state import SessionRegistry, Status

DRIVER = Path(__file__).parent / "driver.js"
LABEL = "frontend"
OPTIONS = {"models": [{"label": "Opus", "hint": "Most capable"},
                      {"label": "Sonnet", "hint": "Fast and capable"},
                      {"label": "Haiku", "hint": "Fastest"}]}

ADMIN_REASON = "Switching to Full access mode requires admin."


def _session(status=Status.IDLE, **kw):
    registry = SessionRegistry()
    sess = registry.get_or_create("claude-" + LABEL)
    sess.label = LABEL
    sess.status = status
    sess.cwd = "/home/alice/web"
    sess.model_name = "claude-opus-4-6"
    sess.last_token_pct = 27
    sess.last_cost_usd = 12.40
    sess.effort_level = "high"
    for key, value in kw.items():
        setattr(sess, key, value)
    sess.last_hook_at = time.monotonic() - 75
    return sess


def detail(status=Status.IDLE, *, can_act=True, is_admin=True, lang="en", over=None, **kw):
    """(payload, grid row) from the real server shaping, plus *over*."""
    from aipager import i18n
    sess = _session(status, **kw)
    now = time.monotonic()
    tr = i18n.get(lang) if lang != "en" else None
    d = session_detail(sess, now, can_act=can_act, is_admin=is_admin, tr=tr)
    row = session_summary(sess, now)
    if over:
        d.update(over)
        for key in ("status", "job_agents", "label"):
            if key in over:
                row[key] = over[key]
    return d, row


def modes(current, *, admin=True, restart_all=False):
    """The ``modes`` list as entrypoints.md documents it (``restarts`` is
    the server's flag: into or out of Full access, or every switch on a
    session that started in Full access)."""
    out = []
    for mid, lab in (("ask", "💬 Ask mode"), ("auto", "🤖 Auto mode"),
                     ("full", "🔓 Full access mode")):
        refused = mid == "full" and not admin
        out.append({"id": mid, "label": lab, "current": mid == current,
                    "available": not refused, "reason": ADMIN_REASON if refused else None,
                    "restarts": restart_all or mid == "full" or current == "full"})
    return out


EFFORT_ON = {"effort_switch": {"available": True, "reason": None,
                               "levels": ["low", "medium", "high", "xhigh", "max", "auto"]}}

TASKS_ACTIONS = {
    "stop": {"available": True, "reason": None},
    "compact": {"available": True, "reason": None},
    "rename": {"available": True, "reason": None},
    "kill": {"available": True, "reason": None},
    "perms": {"available": True, "reason": None},
    "restart": {"available": True, "reason": None},
}


def sc(steps, d_row, **kw):
    d, row = d_row
    out = {"steps": steps, "detail": d, "row": row, "options": OPTIONS, "responses": {}}
    out.update(kw)
    return out


def _post(path, status=200, body=None):
    return {f"/api/sessions/{LABEL}/{path}": {"status": status, "body": body or {}}}


RENAMED = _post("rename", 200, {"status": "renamed", "label": "web-two",
                                "previous_label": LABEL, "changed": True})
MODEL_OK = _post("model", 200, {"status": "switched", "model": "Sonnet",
                                "previous_model": "Opus 4.6", "saved_default": False})
EFFORT_OK = _post("effort", 200, {"status": "switched", "effort": "low",
                                  "previous_effort": "high", "saved_default": False,
                                  "detail": None})
PERMS_SENT = _post("perms", 200, {"status": "sent", "pending": True})
PERMS_SWITCHED = _post("perms", 200, {"status": "switched"})


def scenarios() -> dict:
    S = {}
    idle_ask = dict(over=dict(EFFORT_ON, modes=modes("ask")))
    # ---- header, Info and ⋮ per status (look) ----
    S["look_idle"] = sc("look", detail(**idle_ask))
    S["look_busy"] = sc("look", detail(Status.BUSY, over=dict(EFFORT_ON, modes=modes("ask"))))
    S["look_tasks"] = sc("look", detail(over=dict(EFFORT_ON, status="tasks", job_agents=2,
                                                  actions=TASKS_ACTIONS, modes=modes("ask"))))
    S["look_background"] = sc("look", detail(parked_job="job-1"))
    S["look_gone"] = sc("look", detail(Status.GONE))
    S["look_unknown"] = sc("look", detail(Status.UNKNOWN))
    S["look_readonly"] = sc("look", detail(can_act=False, is_admin=False, **idle_ask))
    S["look_fa_gone"] = sc("look", detail(Status.GONE, lang="fa"), lang="fa")
    S["look_readonly_gone"] = sc("look", detail(Status.GONE, can_act=False, is_admin=False))
    S["look_member"] = sc("look", detail(is_admin=False, over=dict(
        EFFORT_ON, modes=modes("ask", admin=False))))
    S["look_full"] = sc("look", detail(over=dict(EFFORT_ON, modes=modes("full"), mode="full")))
    S["look_plan"] = sc("look", detail(over=dict(
        EFFORT_ON, mode_label="📋 Plan mode",
        modes=[dict(m, current=False) for m in modes("ask")])))
    S["look_effort_null"] = sc("look", detail(over=dict(EFFORT_ON, effort=None)))
    S["look_effort_auto"] = sc("look", detail(over=dict(EFFORT_ON, effort="auto")))
    S["look_effort_off"] = sc("look", detail(over={"effort_switch": {
        "available": False, "reason": "Effort can't change while Claude is working.",
        "levels": []}}))
    S["look_model_off"] = sc("look", detail(over={"model_switch": {
        "available": False, "reason": "Model can't change while Claude is working."}}),
        wait_model_row=False)
    S["look_rename_off"] = sc("look", detail(over={"actions": dict(
        detail()[0]["actions"], rename={"available": False, "reason": "Rename is busy."})}))
    S["readonly_taps"] = sc("tap_everything", detail(can_act=False, is_admin=False, **idle_ask),
                            responses={**RENAMED, **MODEL_OK, **EFFORT_OK, **PERMS_SWITCHED})
    S["gone_taps"] = sc("tap_everything", detail(Status.GONE),
                        responses={**MODEL_OK, **EFFORT_OK, **PERMS_SWITCHED})
    S["background_taps"] = sc("tap_everything", detail(parked_job="job-1"),
                              responses={**MODEL_OK, **EFFORT_OK, **PERMS_SWITCHED})
    # ---- inline rename ----
    for name in ("rename_open", "rename_escape", "rename_cancel", "rename_back",
                 "rename_reopen", "rename_enter", "rename_save_btn", "rename_inflight"):
        S[name] = sc(name, detail(**idle_ask), responses=dict(RENAMED))
    S["rename_invalid"] = sc("rename_invalid", detail(**idle_ask), responses=dict(RENAMED),
                             invalid={"empty": "", "spaces": "   ", "inner_space": "web two",
                                      "leading_hyphen": "-web", "slash": "web/two",
                                      "non_latin": "وب"},
                             valid={"one_char": "a", "max_64": "a" * 64,
                                    "mixed": "Web_2-x", "digit_first": "2web"})
    S["rename_network"] = sc("rename_network", detail(**idle_ask),
                             responses={f"/api/sessions/{LABEL}/rename": {"abort": True}})
    S["rename_conflict"] = sc("rename_refused", detail(**idle_ask), responses=_post(
        "rename", 409, {"error": "conflict", "detail": "A session named web-two already exists."}))
    S["rename_bad_request"] = sc("rename_refused", detail(**idle_ask), responses=_post(
        "rename", 400, {"detail": "'status' is a reserved command name."}))
    S["rename_forbidden"] = sc("rename_refused", detail(**idle_ask), responses=_post(
        "rename", 403, {"error": "forbidden"}))
    # ---- model sheet ----
    S["model_sheet"] = sc("model_sheet", detail(**idle_ask), responses=dict(MODEL_OK))
    S["model_sheet_fa"] = sc("model_sheet", detail(lang="fa", **idle_ask), lang="fa",
                             responses=dict(MODEL_OK))
    S["model_sheet_close"] = sc("model_sheet_close", detail(**idle_ask), responses=dict(MODEL_OK))
    S["model_sheet_change"] = sc("model_sheet_change", detail(**idle_ask),
                                 responses=dict(MODEL_OK))
    S["model_unconfirmed"] = sc("model_unconfirmed", detail(**idle_ask), responses=_post(
        "model", 200, {"status": "unconfirmed", "detail": "not confirmed - check the session."}))
    S["model_sheet_poll_same"] = sc("model_sheet_poll_same", detail(**idle_ask))
    S["model_network"] = sc("model_refused", detail(**idle_ask),
                            responses={f"/api/sessions/{LABEL}/model": {"abort": True}})
    S["model_conflict"] = sc("model_refused", detail(**idle_ask), responses=_post(
        "model", 409, {"detail": "Claude is answering a question right now."}))
    # ---- effort ----
    for lvl in ("auto", "low", "max"):
        S[f"effort_pick_{lvl}"] = sc("effort_pick", detail(**idle_ask), pick=lvl,
                                     responses=dict(EFFORT_OK))
    S["effort_same"] = sc("effort_same", detail(**idle_ask), pick="high",
                          responses=dict(EFFORT_OK))
    S["effort_same_auto"] = sc("effort_same", detail(over=dict(EFFORT_ON, effort="auto")),
                               pick="auto", responses=dict(EFFORT_OK))
    S["effort_keys"] = sc("effort_keys", detail(**idle_ask), key="ArrowRight",
                          responses=dict(EFFORT_OK), **{"from": "high"})
    # Right to left: the arrow that points to the end of the line moves on.
    S["effort_keys_fa"] = sc("effort_keys", detail(lang="fa", **idle_ask), lang="fa",
                             key="ArrowLeft", responses=dict(EFFORT_OK), **{"from": "high"})
    S["effort_refused"] = sc("effort_refused", detail(**idle_ask), responses=_post(
        "effort", 409, {"detail": "Claude is answering a question right now."}))
    S["effort_network"] = sc("effort_refused", detail(**idle_ask),
                             responses={f"/api/sessions/{LABEL}/effort": {"abort": True}})
    # ---- permissions ----
    S["mode_auto_now"] = sc("mode_tap", detail(**idle_ask), pick="auto",
                            responses=dict(PERMS_SENT))
    S["mode_ask_now_busy"] = sc("mode_tap", detail(Status.BUSY, over=dict(
        EFFORT_ON, modes=modes("auto"), mode="auto")), pick="ask", responses=dict(PERMS_SENT))
    S["mode_full_ok"] = sc("mode_tap", detail(**idle_ask), pick="full", answer="ok",
                           responses=dict(PERMS_SWITCHED))
    S["mode_full_cancel"] = sc("mode_tap", detail(**idle_ask), pick="full", answer="cancel",
                               responses=dict(PERMS_SWITCHED))
    S["mode_leave_full"] = sc("mode_tap", detail(over=dict(EFFORT_ON, modes=modes("full"),
                                                           mode="full")),
                              pick="auto", answer="ok", responses=dict(PERMS_SWITCHED))
    S["mode_restart_all"] = sc("mode_tap", detail(over=dict(
        EFFORT_ON, modes=modes("ask", restart_all=True))), pick="auto", answer="ok",
        responses=dict(PERMS_SWITCHED))
    S["mode_busy_full"] = sc("mode_tap", detail(Status.BUSY, over=dict(
        EFFORT_ON, modes=modes("ask"))), pick="full", answer="none",
        responses=dict(PERMS_SWITCHED))
    S["mode_tasks_full"] = sc("mode_tap", detail(over=dict(
        EFFORT_ON, status="tasks", job_agents=2, actions=TASKS_ACTIONS, modes=modes("ask"))),
        pick="full", answer="none", responses=dict(PERMS_SWITCHED))
    S["mode_member_full"] = sc("mode_tap", detail(is_admin=False, over=dict(
        EFFORT_ON, modes=modes("ask", admin=False))), pick="full", answer="ok",
        responses=dict(PERMS_SWITCHED))
    S["mode_current"] = sc("mode_tap", detail(**idle_ask), pick="ask", answer="ok",
                           responses=dict(PERMS_SWITCHED))
    S["mode_confirm_change"] = sc("mode_confirm_change", detail(**idle_ask),
                                  responses=dict(PERMS_SWITCHED),
                                  modes_after=modes("ask", admin=False))
    S["mode_inflight"] = sc("mode_inflight", detail(**idle_ask), pick="auto",
                            responses=dict(PERMS_SENT))
    S["mode_refused"] = sc("mode_tap", detail(**idle_ask), pick="auto", answer="none",
                           responses=_post("perms", 403, {"detail": "You can't change modes."}))
    S["mode_bg_busy"] = sc("mode_bg_busy", detail(**idle_ask), pick="auto",
                           responses=_post("perms", 409, {
                               "error": "bg_busy", "can_force": True,
                               "detail": "The background job is still working."}))
    # ---- a layer opened over the inline rename: the top layer closes first ----
    for layer in ("sheet", "menu"):
        for press in ("back", "escape"):
            S[f"rename_{layer}_{press}"] = sc("rename_layer_back", detail(**idle_ask),
                                               layer=layer, press=press,
                                               responses={**RENAMED, **MODEL_OK})
    # ---- focus after a pick settles (keyboard) ----
    S["focus_effort"] = sc("focus_after_pick", detail(**idle_ask), kind="effort", pick="low",
                           after={"effort": "low"}, responses=dict(EFFORT_OK))
    S["focus_model"] = sc("focus_after_pick", detail(**idle_ask), kind="model", pick="Sonnet",
                          responses=dict(MODEL_OK))
    S["focus_mode_now"] = sc("focus_after_pick", detail(**idle_ask), kind="mode", pick="auto",
                             after={"mode": "auto", "modes": modes("auto")},
                             responses=dict(PERMS_SENT))
    S["focus_mode_confirm"] = sc("focus_after_pick", detail(**idle_ask), kind="mode", pick="full",
                                 after={"mode": "full", "modes": modes("full")},
                                 responses=dict(PERMS_SWITCHED))
    # ---- reduced motion: the sheet does not rise; the control run does ----
    S["sheet_motion_reduced"] = sc("sheet_motion", detail(**idle_ask), reduced_motion=True)
    S["sheet_motion_normal"] = sc("sheet_motion", detail(**idle_ask))
    return S


def _langs() -> dict:
    out = {"en": {"code": "en", "page": index_html(), "catalog": None, "ui": None}}
    cat = ui_text.catalog("fa")
    out["fa"] = {"code": "fa", "page": index_html(lang="fa"), "catalog": cat,
                 "ui": {"code": "fa", "rtl": bool(cat["rtl"]),
                        "v": ui_text.catalog_version("fa")}}
    return out


@pytest.fixture(scope="session")
def page_run(tmp_path_factory):
    """Every scenario's observations: {scenario: {observation: value}}."""
    exe = shutil.which("node") or shutil.which("nodejs")
    if not exe:
        pytest.skip("node not available")
    tmp = tmp_path_factory.mktemp("sessionpage")
    cfg = {"langs": _langs(), "scenarios": scenarios()}
    path = tmp / "cfg.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    env = dict(os.environ, TMPDIR=str(tmp))
    proc = subprocess.run([exe, str(DRIVER), str(path)], capture_output=True, text=True,
                          timeout=900, env=env)
    assert proc.returncode == 0, proc.stderr[-3000:]
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    if "skip" in out:
        pytest.skip(out["skip"])
    assert out["errors"] == [], out["errors"]
    return out["results"]


@pytest.fixture
def run(page_run):
    """``run(name)``: that scenario's observations, failing loudly when the
    driver could not finish it."""
    def get(name):
        res = page_run[name]
        assert "__driver_error" not in res, res["__driver_error"]
        return res
    return get


def text_of(msg, lang="en", **kw) -> str:
    """A page text as the viewer reads it (Msg is the English text)."""
    s = str(msg)
    if lang != "en":
        s = ui_text.catalog(lang)["strings"].get(msg.key, s)
    return s.format(**kw) if kw else s


MARKS = dict.fromkeys(map(ord, "\u200e\u200f\u2066\u2067\u2068\u2069"))


def bare(s) -> str:
    """*s* without direction marks and isolates (fa wraps texts in them)."""
    return (s or "").translate(MARKS).strip()
