"""Execute the Mini App's JavaScript and drive a real interaction.

Every other test in this suite inspects the page as *text*. That has now
missed four separate runtime defects in a row, each of which looked
perfectly correct when read:

  * `pollTick` treating a third view as a session detail, bouncing the
    operator out of the New session form
  * `hidden` being silently overridden by an author `display:` rule
  * `saveSessionPreference` called with transposed arguments
  * `sessionSaveSeq` deleted by a refactor, so every tap on a per-session
    setting threw `ReferenceError` on the handler's first line and did
    nothing at all

The last one is the reason this file exists. A static check cannot catch a
missing declaration; running the code can, in about 40ms. node is present
on this machine and in CI images generally, and the test skips cleanly
where it is not — a skipped test is honest, a green text-inspection test
that cannot see the bug is not.

The harness (`tests/js/miniapp_smoke.js`) is a ~120-line DOM shim: enough
`createElement`/`appendChild`/`addEventListener`/`click` to render the
settings groups and tap one. It stubs `fetch` and records the requests, so
the assertion is "tapping an option issues the right PUT", which is
precisely what the operator reported as not working.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HARNESS = Path(__file__).parent / "js" / "miniapp_smoke.js"
FORM_HARNESS = Path(__file__).parent / "js" / "miniapp_newsession.js"


@pytest.fixture(scope="module")
def node_bin():
    exe = shutil.which("node") or shutil.which("nodejs")
    if not exe:
        pytest.skip("node not available — JS smoke test skipped")
    return exe


def test_tapping_a_per_session_setting_issues_the_write(node_bin, tmp_path):
    """Render the real page, expand a settings group, tap an option, and
    assert a PUT to that session's own preference route goes out.

    Fails on: a missing/renamed variable, a handler that throws, a
    transposed argument, a group that will not expand, a control disabled
    despite `can_edit`, or a wrong URL.
    """
    from aipager.miniapp.static import INDEX_HTML

    page = tmp_path / "page.html"
    page.write_text(INDEX_HTML, encoding="utf-8")

    proc = subprocess.run(
        [node_bin, str(HARNESS), str(page)],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, (
        "the page's own JavaScript failed when driven:\n"
        f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    )
    assert "ok: expand -> tap -> PUT" in proc.stdout, proc.stdout


def test_the_harness_actually_detects_a_broken_page(node_bin, tmp_path):
    """Guard the guard. If the shim silently stopped exercising the page,
    the test above would pass on anything — the failure mode this whole
    file exists to escape.

    Reintroduces the exact shipped bug (delete the `sessionSaveSeq`
    declaration) and asserts the harness rejects that page.
    """
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    broken = SOURCE_INDEX_HTML.replace("var sessionSaveSeq = Object.create(null);", "", 1)
    assert broken != SOURCE_INDEX_HTML, "declaration not found — page changed shape"

    page = tmp_path / "broken.html"
    page.write_text(broken, encoding="utf-8")

    proc = subprocess.run(
        [node_bin, str(HARNESS), str(page)],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode != 0, (
        "harness passed a page whose save handler throws on every tap — "
        "it is no longer exercising the interaction"
    )


def _drive_form(node_bin, tmp_path, html, name="page.html", scenario=None):
    """Drive the form harness. `scenario` picks which shape of scope the
    server is pretending to be — see SCENARIOS in the harness."""
    page = tmp_path / name
    page.write_text(html, encoding="utf-8")
    return subprocess.run(
        [node_bin, str(FORM_HARNESS), str(page)] + ([scenario] if scenario else []),
        capture_output=True, text=True, timeout=60,
    )


@pytest.mark.parametrize("scenario, sent", [
    ("modes", "full"), ("modes_member", "auto"), ("modes_default_ask", "full"),
], ids=["admin", "member", "default-ask"])
def test_new_session_form_offers_three_modes_on_the_default(node_bin, tmp_path, scenario,
                                                           sent):
    """Ask, Auto and Full access; it starts on the viewer's default (Auto
    unless the chat says otherwise); Full access only for an admin; the
    create request carries the mode, never the old boolean."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_form(node_bin, tmp_path, INDEX_HTML, scenario=scenario)
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert f"ok: modes {scenario} -> {sent}" in proc.stdout, proc.stdout


def test_new_session_form_applies_every_setting_it_offers(node_bin, tmp_path):
    """Drive the real form end to end: render controls for model, working
    directory, permission mode and the reply-style settings; type a
    full model name; create a folder and have it selected; then submit and
    check what each request actually carried.

    The reply-style settings are the only part of the form applied by the
    CLIENT after creation (via the per-session preferences route) rather
    than passed to the launch, so nothing on the server side would notice
    if that step silently stopped happening. The typed model and the
    created folder have the same property in reverse — the server sees
    only what the form chose to send.
    """
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_form(node_bin, tmp_path, INDEX_HTML)
    assert proc.returncode == 0, (
        f"new-session form failed when driven:\nstdout: {proc.stdout}\n"
        f"stderr: {proc.stderr}"
    )
    assert "ok: reveal -> Enter -> POST /api/directories -> POST /api/sessions -> PUT" \
        in proc.stdout, proc.stdout


def test_a_scope_with_no_directories_still_works(node_bin, tmp_path):
    """A fresh install has no allowed roots at all. The picker must fall
    back to the lone "Default" option and post `cwd: ""` — the behaviour
    that existed before there was a picker — and must NOT offer New
    folder, which would have nowhere to create.
    """
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_form(node_bin, tmp_path, INDEX_HTML, "empty.html", scenario="empty")
    assert proc.returncode == 0, (
        f"empty-directory scope failed:\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    )
    assert 'ok: no directories -> one Default row -> cwd ""' in proc.stdout, proc.stdout


def test_new_folder_on_the_default_row_says_why_it_cannot_run(node_bin, tmp_path):
    """"Default" is a selection with no path behind it, so it cannot be a
    parent. Opening New folder on it must state that rather than present
    an empty field and a dead button — the same rule the model reveal
    follows, applied to the one place it was missing.
    """
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_form(
        node_bin, tmp_path, INDEX_HTML, "noparent.html", scenario="noparent",
    )
    assert proc.returncode == 0, (
        f"no-parent scope failed:\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    )
    assert "ok: no parent -> create-folder disabled WITH a stated reason" \
        in proc.stdout, proc.stdout


def test_the_harness_detects_a_dead_create_folder_button(node_bin, tmp_path):
    """Guard the guard for the case above: drop the explanation and the
    no-parent scenario must fail rather than pass on an empty note."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    broken = SOURCE_INDEX_HTML.replace(
        'folderNote.textContent = t("ui.new.pick_dir_first");',
        'folderNote.textContent = "";', 1,
    )
    assert broken != SOURCE_INDEX_HTML, "folder-note code not found"

    proc = _drive_form(
        node_bin, tmp_path, broken, "broken-note.html", scenario="noparent",
    )
    assert proc.returncode != 0, (
        "harness passed a page whose create-folder button is dead and silent"
    )


def test_the_form_harness_detects_a_dropped_preference_step(node_bin, tmp_path):
    """Guard the guard: if the client stopped applying the chosen
    reply-style settings, the harness must say so rather than pass."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    # neuter the post-create preference writes
    broken = SOURCE_INDEX_HTML.replace(
        "var writes = Object.keys(newState.prefs).map(function (field) {",
        "var writes = [].map(function (field) {", 1,
    )
    assert broken != SOURCE_INDEX_HTML, "preference-application code not found"

    proc = _drive_form(node_bin, tmp_path, broken, "broken.html")
    assert proc.returncode != 0, (
        "harness passed a page that silently drops the chosen settings"
    )


def test_the_form_harness_detects_a_dropped_typed_model(node_bin, tmp_path):
    """Guard the guard: send the picked *option* instead of the resolved
    choice, and a typed full model name silently becomes the sentinel.

    This is the shape of the bug the form is most exposed to — the value
    on screen and the value posted are computed in two different places.
    """
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    broken = SOURCE_INDEX_HTML.replace("model: chosenModel(),", "model: newState.model,", 1)
    assert broken != SOURCE_INDEX_HTML, "model-resolution code not found"

    proc = _drive_form(node_bin, tmp_path, broken, "broken-model.html")
    assert proc.returncode != 0, (
        "harness passed a page that posts the sentinel instead of the typed model"
    )


def test_the_form_harness_detects_a_folder_that_is_not_selected(node_bin, tmp_path):
    """Guard the guard: creating the folder but not selecting it would
    launch the session in whatever was picked before — silently, since the
    folder really was created and the notice really did appear."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    broken = SOURCE_INDEX_HTML.replace(
        "      newState.cwd = path;\n      newState.folderOpen = false;",
        "      newState.folderOpen = false;", 1,
    )
    assert broken != SOURCE_INDEX_HTML, "folder-selection code not found"

    proc = _drive_form(node_bin, tmp_path, broken, "broken-folder.html")
    assert proc.returncode != 0, (
        "harness passed a page that creates a folder and then ignores it"
    )


# ===== session detail-page write actions (Stop/Kill/Resume/Delete) ========
#
# Same harness (miniapp_smoke.js), driven with a scenario argument this
# time — the settings-panel test above still passes none, exercising the
# default flow unchanged.

def _drive_controls(node_bin, tmp_path, html, scenario, name="controls.html"):
    page = tmp_path / name
    page.write_text(html, encoding="utf-8")
    return subprocess.run(
        [node_bin, str(HARNESS), str(page), scenario],
        capture_output=True, text=True, timeout=60,
    )


def test_stop_button_sends_one_post_and_refreshes(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, "stop_busy")
    assert proc.returncode == 0, (
        f"stop scenario failed when driven:\nstdout: {proc.stdout}\n"
        f"stderr: {proc.stderr}"
    )
    assert "ok: stop -> menu -> one POST /api/sessions/dev/stop" in proc.stdout, proc.stdout


def test_stop_that_ended_agents_shows_the_servers_words(node_bin, tmp_path):
    """Roadmap 8.121 F5: the stop route's ``detail`` (how many background
    agents were stopped, the shells left running) is the notice, as it is
    for resume; the flow stays in the app."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, "stop_detail")
    assert proc.returncode == 0, (
        f"stop detail scenario failed when driven:\nstdout: {proc.stdout}\n"
        f"stderr: {proc.stderr}"
    )
    assert "ok: stop that ended agents -> notice shows the server's detail" in proc.stdout


def test_kill_requires_confirming_a_modal(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, "kill_idle")
    assert proc.returncode == 0, (
        f"kill scenario failed when driven:\nstdout: {proc.stdout}\n"
        f"stderr: {proc.stderr}"
    )
    assert "ok: kill -> menu -> modal -> POST /api/sessions/dev/kill -> grid" \
        in proc.stdout, proc.stdout


def test_resume_button_sends_one_post_when_transcript_present(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, "resume_gone")
    assert proc.returncode == 0, (
        f"resume scenario failed when driven:\nstdout: {proc.stdout}\n"
        f"stderr: {proc.stderr}"
    )
    assert "ok: resume -> menu -> one POST /api/sessions/dev/resume" in proc.stdout, proc.stdout


def test_resume_button_is_inert_with_reason_when_no_transcript(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(
        node_bin, tmp_path, INDEX_HTML, "resume_gone_no_transcript",
    )
    assert proc.returncode == 0, (
        f"resume-no-transcript scenario failed when driven:\nstdout: {proc.stdout}\n"
        f"stderr: {proc.stderr}"
    )
    assert "ok: resume inert with reason" in proc.stdout, proc.stdout


def test_delete_requires_confirming_a_modal_and_returns_to_grid(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, "delete_gone")
    assert proc.returncode == 0, (
        f"delete scenario failed when driven:\nstdout: {proc.stdout}\n"
        f"stderr: {proc.stderr}"
    )
    assert "ok: delete -> menu -> modal -> DELETE /api/sessions/dev -> grid" \
        in proc.stdout, proc.stdout


def test_the_harness_detects_a_kill_that_skips_confirmation(node_bin, tmp_path):
    """Guard the guard: make every action act straight from the menu, so
    Kill never raises its confirm modal. The kill scenario's own
    "issued a request before any confirmation" assertion must catch it."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    broken = SOURCE_INDEX_HTML.replace(
        "    if (!CONFIRM_ACTIONS[action]) {", "    if (true) {", 1,
    )
    assert broken != SOURCE_INDEX_HTML, "confirm-routing code not found — page changed shape"

    proc = _drive_controls(
        node_bin, tmp_path, broken, "kill_idle", name="broken-kill.html",
    )
    assert proc.returncode != 0, (
        "harness passed a page whose Kill button skips the confirm step"
    )


def test_the_harness_detects_a_dead_resume_button_with_no_reason(node_bin, tmp_path):
    """Guard the guard: blank out the disabled-reason text, and a Resume
    button with no transcript renders inert but silent."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    broken = SOURCE_INDEX_HTML.replace(
        'note.className = "menu-note";\n          note.textContent = plain(entry.reason);',
        'note.className = "menu-note";\n          note.textContent = "";', 1,
    )
    assert broken != SOURCE_INDEX_HTML, "reason-rendering code not found — page changed shape"

    proc = _drive_controls(
        node_bin, tmp_path, broken, "resume_gone_no_transcript",
        name="broken-resume.html",
    )
    assert proc.returncode != 0, (
        "harness passed a page whose disabled Resume button shows no reason"
    )


def test_the_form_harness_detects_a_rebuild_on_every_keystroke(node_bin, tmp_path):
    """Guard the guard, and the regression test for the defect itself.

    Wiring the text inputs to the structural render is what the form used
    to do: every character destroyed and rebuilt every option group in
    `#view-new`, which is visible flicker on a phone and throws away the
    open/closed state the operator is looking at. Putting that back must
    fail the harness.
    """
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    broken = SOURCE_INDEX_HTML.replace(
        'document.getElementById("new-model-name").addEventListener("input", refreshNewForm);',
        'document.getElementById("new-model-name").addEventListener("input", renderNewForm);',
        1,
    )
    assert broken != SOURCE_INDEX_HTML, "model input listener not found"

    proc = _drive_form(node_bin, tmp_path, broken, "broken-rerender.html")
    assert proc.returncode != 0, (
        "harness passed a page that rebuilds every group on every keystroke"
    )


def test_the_form_harness_detects_a_reveal_left_outside_its_group(node_bin, tmp_path):
    """Guard the guard: the whole point of a conditional reveal is that
    the input and the option that revealed it read as one thing. An input
    rendered somewhere else on the page is the layout this replaced."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    broken = SOURCE_INDEX_HTML.replace(
        "        if (opts.reveal && opts.reveal.after === o.value) {\n"
        "          list.appendChild(opts.reveal.node);\n"
        "        }", "", 1,
    )
    assert broken != SOURCE_INDEX_HTML, "reveal placement code not found"

    proc = _drive_form(node_bin, tmp_path, broken, "broken-reveal.html")
    assert proc.returncode != 0, (
        "harness passed a page that never moves a reveal into its group"
    )


def test_the_form_harness_detects_a_stale_collapsed_model_header(node_bin, tmp_path):
    """Guard the guard: the collapsed Model header must show what was
    typed. Rendering the option's own label leaves it reading `Other
    model` forever — it names the row instead of the answer."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    broken = SOURCE_INDEX_HTML.replace(
        "if (modelValueNode) { modelValueNode.textContent = modelValueText(); }", "", 1,
    )
    assert broken != SOURCE_INDEX_HTML, "header-refresh code not found"

    proc = _drive_form(node_bin, tmp_path, broken, "broken-header.html")
    assert proc.returncode != 0, (
        "harness passed a page whose collapsed header ignores what was typed"
    )


def test_the_form_harness_detects_the_duplicated_default_directory(node_bin, tmp_path):
    """Guard the guard: the daemon's own directory is in `directories`
    under its real path, so offering a separate `Default` row as well
    lists one directory twice — which is what the operator saw."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    broken = SOURCE_INDEX_HTML.replace("if (!dirs.length || !defaultDir) {", "if (true) {", 1)
    assert broken != SOURCE_INDEX_HTML, "default-directory branch not found"

    proc = _drive_form(node_bin, tmp_path, broken, "broken-dupe.html")
    assert proc.returncode != 0, (
        "harness passed a page that lists the daemon's directory twice"
    )


def test_back_closes_the_confirm_modal_instead_of_leaving_the_page(
    node_bin, tmp_path,
):
    """Telegram's back button is registered once at startup and used to
    go straight to the grid. With a modal open that is a trapdoor, not a
    dismissal: the operator loses the page as well as the dialog. Back
    must close the top layer and leave them where they were — and must
    still navigate once nothing is open."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(
        node_bin, tmp_path, INDEX_HTML, "modal_back_closes", name="back.html",
    )
    assert proc.returncode == 0, (
        f"back scenario failed when driven:\nstdout: {proc.stdout}\n"
        f"stderr: {proc.stderr}"
    )
    assert "ok: back closes the modal and stays on the page" in proc.stdout, proc.stdout


def test_the_backdrop_cancels_without_performing_the_action(node_bin, tmp_path):
    """A stray tap outside the dialog must mean "no", never "yes"."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(
        node_bin, tmp_path, INDEX_HTML, "backdrop_cancels", name="backdrop.html",
    )
    assert proc.returncode == 0, (
        f"backdrop scenario failed when driven:\nstdout: {proc.stdout}\n"
        f"stderr: {proc.stderr}"
    )
    assert "ok: backdrop cancels, no request issued" in proc.stdout, proc.stdout


def test_the_harness_detects_back_leaving_the_page_with_a_modal_open(
    node_bin, tmp_path,
):
    """Guard the guard for the trapdoor: restore the old unconditional
    back handler and the scenario must fail rather than pass."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    # (2026-12-07: the rename cancel sits between the layer close and
    # showGrid, so the close is removed on its own.)
    broken = SOURCE_INDEX_HTML.replace(
        "      if (overlayCloser) { overlayCloser(); return; }\n"
        '      if (renameEdit && currentView.type === "detail") { cancelRenameInline(); return; }\n'
        "      showGrid();",
        '      if (renameEdit && currentView.type === "detail") { cancelRenameInline(); return; }\n'
        "      showGrid();", 1,
    )
    assert broken != SOURCE_INDEX_HTML, "back-handler code not found — page changed shape"

    proc = _drive_controls(
        node_bin, tmp_path, broken, "modal_back_closes", name="broken-back.html",
    )
    assert proc.returncode != 0, (
        "harness passed a page where Back abandons the session page"
    )


def test_the_harness_detects_a_backdrop_that_confirms(node_bin, tmp_path):
    """Guard the guard: wire the backdrop to the confirm action instead
    of to cancel — a stray tap would then delete a session."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    broken = SOURCE_INDEX_HTML.replace(
        'document.getElementById("overlay").addEventListener("click", dismissOverlay);',
        'document.getElementById("overlay").addEventListener("click", onConfirmTap);', 1,
    )
    assert broken != SOURCE_INDEX_HTML, "backdrop wiring not found — page changed shape"

    proc = _drive_controls(
        node_bin, tmp_path, broken, "backdrop_cancels", name="broken-backdrop.html",
    )
    assert proc.returncode != 0, (
        "harness passed a page whose backdrop performs the destructive action"
    )


def test_a_session_with_no_actions_shows_no_kebab(node_bin, tmp_path):
    """A status the daemon has never characterised yields an empty
    `actions` object. Offering the ⋮ anyway would open an empty menu —
    an affordance that promises something and delivers nothing."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(
        node_bin, tmp_path, INDEX_HTML, "no_actions", name="noactions.html",
    )
    assert proc.returncode == 0, (
        f"no-actions scenario failed:\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    )
    assert "ok: no actions -> no kebab, no empty menu" in proc.stdout, proc.stdout


def test_the_harness_detects_a_kebab_offered_with_no_actions(node_bin, tmp_path):
    """Guard the guard for the above."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    broken = SOURCE_INDEX_HTML.replace(
        "    kebab.hidden = count === 0;", "    kebab.hidden = false;", 1,
    )
    assert broken != SOURCE_INDEX_HTML, "kebab-visibility code not found — page changed shape"

    proc = _drive_controls(
        node_bin, tmp_path, broken, "no_actions", name="broken-kebab.html",
    )
    assert proc.returncode != 0, (
        "harness passed a page that offers a kebab with nothing behind it"
    )


def test_reset_to_defaults_asks_before_discarding_overrides(node_bin, tmp_path):
    """It clears every one of a session's own settings with no undo, and
    it used to do that on a single tap. It now goes through the same
    confirm dialog the destructive session actions use — and cancelling
    must leave the overrides untouched, not merely close the dialog."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(
        node_bin, tmp_path, INDEX_HTML, "reset_confirm", name="reset.html",
    )
    assert proc.returncode == 0, (
        f"reset scenario failed:\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    )
    assert "ok: reset asks, cancel is safe, confirm clears the override" \
        in proc.stdout, proc.stdout


def test_the_harness_detects_a_reset_that_skips_its_confirmation(node_bin, tmp_path):
    """Guard the guard: restore the old one-tap behaviour and the
    scenario must fail rather than pass."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    broken = SOURCE_INDEX_HTML.replace(
        '    openConfirm({\n      title: t("ui.confirm.reset"),',
        '    resetSessionSettings(); return; openConfirm({\n'
        '      title: t("ui.confirm.reset"),', 1,
    )
    assert broken != SOURCE_INDEX_HTML, "reset-confirm code not found — page changed shape"

    proc = _drive_controls(
        node_bin, tmp_path, broken, "reset_confirm", name="broken-reset.html",
    )
    assert proc.returncode != 0, (
        "harness passed a page where Reset to defaults fires on one tap"
    )


def test_a_menu_left_open_closes_when_the_session_changes_under_it(
    node_bin, tmp_path,
):
    """The menu is built once from the last poll. If the session changes
    underneath — someone kills it from chat, its transcript is cleaned
    up — leaving the menu up would have it offering something the server
    would now refuse, and silently redrawing it would move rows under a
    finger. It closes and says why.

    Covers both shapes of change: a different set of actions, and the
    same set with one newly unavailable.
    """
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(
        node_bin, tmp_path, INDEX_HTML, "menu_drift_closes", name="drift.html",
    )
    assert proc.returncode == 0, (
        f"drift scenario failed:\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    )
    assert "ok: a changed session closes its open menu and says so" \
        in proc.stdout, proc.stdout


def test_a_cancelled_confirm_does_not_leak_into_the_next_one(node_bin, tmp_path):
    """`confirmAction` (session actions) and `confirmRun` (Reset) are
    separate fields consumed by one handler. A stale one would make the
    dialog on screen perform the OTHER action."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(
        node_bin, tmp_path, INDEX_HTML, "confirm_isolation", name="isolation.html",
    )
    assert proc.returncode == 0, (
        f"isolation scenario failed:\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    )
    assert "ok: a cancelled confirm does not leak into the next one" \
        in proc.stdout, proc.stdout


def test_the_harness_detects_a_menu_that_ignores_a_changed_session(
    node_bin, tmp_path,
):
    """Guard the guard. This mechanism shipped with ZERO coverage in the
    first pass — the whole block could be deleted and all ten scenarios
    still passed."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    broken = SOURCE_INDEX_HTML.replace(
        "    if (overlayCloser && overlayGuard && overlayGuard.fn(data) !== overlayGuard.sig) {\n"
        "      closeOverlay();\n"
        '      showNotice(t("ui.menu.changed"));\n'
        "    }", "", 1,
    )
    assert broken != SOURCE_INDEX_HTML, "drift-guard code not found — page changed shape"

    proc = _drive_controls(
        node_bin, tmp_path, broken, "menu_drift_closes", name="broken-drift.html",
    )
    assert proc.returncode != 0, (
        "harness passed a page whose open menu ignores the session changing"
    )


def test_the_harness_detects_a_change_check_blind_to_availability(
    node_bin, tmp_path,
):
    """Guard the guard, narrower: a signature built from which actions
    exist — ignoring whether each can run — misses a Resume going
    inert."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    broken = SOURCE_INDEX_HTML.replace(
        '        return k + ":" + (data.actions[k].available ? "1" : "0");',
        "        return k;", 1,
    )
    assert broken != SOURCE_INDEX_HTML, "signature code not found — page changed shape"

    proc = _drive_controls(
        node_bin, tmp_path, broken, "menu_drift_closes", name="broken-sig.html",
    )
    assert proc.returncode != 0, (
        "harness passed a page whose change check ignores availability"
    )


def test_the_page_contains_no_stray_control_characters():
    """The CSS and JS live in plain (non-raw) Python triple-quoted
    strings, so a CSS escape like `\\1F480` is eaten by Python as the
    octal escape `\\1` and ships as U+0001 followed by the literal text
    "F480" — which is exactly what the operator saw in the action menu.

    Nothing caught it: the page still parsed, every driven scenario still
    passed, and the damage was purely visual. A sweep for C0 controls is
    the cheap general guard, since any future escape written the same way
    lands here too.
    """
    from aipager.miniapp.static import INDEX_HTML

    allowed = {"\n", "\t", "\r"}
    bad = sorted({
        ch for ch in INDEX_HTML
        if (ord(ch) < 0x20 or ord(ch) == 0x7F) and ch not in allowed
    })
    assert not bad, (
        "control characters in the served page — almost certainly a CSS or "
        f"JS backslash escape eaten by Python: {[hex(ord(c)) for c in bad]}"
    )


def test_the_action_menu_icons_are_inline_svg_symbols():
    """Replaces the emoji-code-point pin (roadmap 8.44): the emoji icon
    language rendered differently per platform and is retired for inline
    line icons. Every action the menu can show has a symbol in the page's
    own sprite, and the menu builds its icon from the action key."""
    import re

    from aipager.miniapp.static import INDEX_HTML

    order = re.search(r"var ACTION_ORDER = \[([^\]]*)\]", INDEX_HTML)
    assert order, "ACTION_ORDER not found"
    keys = re.findall(r'"(\w+)"', order.group(1))
    # Clear conversation (2026-11-13) made it eleven.
    assert len(keys) == 11, keys
    symbols = set(re.findall(r'<symbol id="i-([\w-]+)"', INDEX_HTML))
    missing = [k for k in keys if k not in symbols]
    assert not missing, f"actions with no icon: {missing}"
    assert "glyph.innerHTML = icon(key);" in INDEX_HTML
    # And no emoji icon survives as a CSS `content:` glyph.
    assert not re.search(r"\.menu-item\.act-\w+::before", INDEX_HTML)


# ===== Mini App session MENU actions (perms/clearqueue/compact/restart/
#       rename) — design.md: "Mini App session menu actions" ============
#
# Same harness (miniapp_smoke.js), new scenarios. Every guard below is
# verified per the project's own burned lesson (spec.md/design.md):
# remove the production line, confirm THIS test fails with a specific
# reason, then confirm the mutation actually reproduces the defect
# (the mutated string genuinely differs, not an accidental no-op) —
# see implementation.md's guard -> mutation -> failing-test table.

def test_restart_idle_opens_confirm_and_posts(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, "restart_idle")
    assert proc.returncode == 0, (
        f"restart_idle scenario failed:\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    )
    assert "ok: restart idle -> menu -> modal -> POST /api/sessions/dev/restart" \
        in proc.stdout, proc.stdout


def test_restart_busy_opens_confirm_and_posts(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, "restart_busy")
    assert proc.returncode == 0, (
        f"restart_busy scenario failed:\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    )
    assert "ok: restart busy -> menu -> modal -> POST /api/sessions/dev/restart" \
        in proc.stdout, proc.stdout


def test_clearqueue_busy_acts_without_confirmation(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, "clearqueue_busy")
    assert proc.returncode == 0, (
        f"clearqueue_busy scenario failed:\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    )
    assert "ok: clearqueue -> menu -> one POST /api/sessions/dev/clearqueue" \
        in proc.stdout, proc.stdout


def test_the_harness_detects_clearqueue_gaining_a_confirmation(node_bin, tmp_path):
    """Guard the guard: Clear queue is recoverable and must NOT gain a
    confirm step — if CONFIRM_ACTIONS ever grows to include it, the
    scenario's own single-POST assertion must catch it."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    old = ("var CONFIRM_ACTIONS = { kill: true, delete: true, perms: true, restart: true, "
           "clear: true };")
    new = ("var CONFIRM_ACTIONS = { kill: true, delete: true, perms: true, "
           "restart: true, clear: true, clearqueue: true };")
    assert old in SOURCE_INDEX_HTML, "CONFIRM_ACTIONS declaration not found — page changed shape"
    broken = SOURCE_INDEX_HTML.replace(old, new, 1)
    assert broken != SOURCE_INDEX_HTML, "mutation was a no-op"

    proc = _drive_controls(
        node_bin, tmp_path, broken, "clearqueue_busy", name="broken-clearqueue.html",
    )
    assert proc.returncode != 0, (
        "harness passed a page where Clear queue now asks for confirmation"
    )


def test_clear_conversation_asks_in_app_before_posting(node_bin, tmp_path):
    """Clear conversation sits first after the divider, opens the in-app
    confirm (title, body, Cancel focused) and sends nothing until its
    button is tapped; then exactly one POST, and the done notice."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, "clear_idle")
    assert proc.returncode == 0, (
        f"clear_idle scenario failed:\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    )
    assert "ok: clear -> menu -> confirm -> one POST /api/sessions/dev/clear" \
        in proc.stdout, proc.stdout


def test_clear_conversation_refused_shows_the_servers_reason(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, "clear_refused")
    assert proc.returncode == 0, (
        f"clear_refused scenario failed:\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    )
    assert "ok: clear refused -> the notice shows the server's reason" in proc.stdout, \
        proc.stdout


def test_the_harness_detects_clear_losing_its_confirmation(node_bin, tmp_path):
    """Guard the guard: Clear conversation wipes a conversation, so it must
    keep its confirm; a page that drops it from CONFIRM_ACTIONS must fail
    the scenario (it would POST on the first tap)."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    old = ("var CONFIRM_ACTIONS = { kill: true, delete: true, perms: true, restart: true, "
           "clear: true };")
    new = "var CONFIRM_ACTIONS = { kill: true, delete: true, perms: true, restart: true };"
    assert old in SOURCE_INDEX_HTML, "CONFIRM_ACTIONS declaration not found — page changed shape"
    broken = SOURCE_INDEX_HTML.replace(old, new, 1)
    proc = _drive_controls(node_bin, tmp_path, broken, "clear_idle", name="broken-clear.html")
    assert proc.returncode != 0, "harness passed a page where Clear conversation asks nothing"


def test_compact_busy_queues_acts_without_confirmation(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, "compact_busy_queues")
    assert proc.returncode == 0, (
        f"compact_busy_queues scenario failed:\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    )
    assert "ok: compact busy -> menu -> one POST /api/sessions/dev/compact (queues)" \
        in proc.stdout, proc.stdout


def test_compact_idle_sends_acts_without_confirmation(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, "compact_idle_sends")
    assert proc.returncode == 0, (
        f"compact_idle_sends scenario failed:\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    )
    assert "ok: compact idle -> menu -> one POST /api/sessions/dev/compact (sends)" \
        in proc.stdout, proc.stdout


def test_compact_queue_full_is_inert_with_reason(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, "compact_queue_full")
    assert proc.returncode == 0, (
        f"compact_queue_full scenario failed:\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    )
    assert "ok: compact queue full -> disabled with reason, no fetch" in proc.stdout, proc.stdout


def test_menu_grouping_divider_sits_between_the_two_groups(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, "menu_grouping_divider")
    assert proc.returncode == 0, (
        f"menu_grouping_divider scenario failed:\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    )
    assert "ok: divider sits between the last control item and the first destructive one" \
        in proc.stdout, proc.stdout


def test_the_harness_detects_a_missing_menu_divider(node_bin, tmp_path):
    """Guard the guard. This mechanism ships with ZERO coverage the
    moment its own scenario is removed — pinning it the same way the
    pre-existing menu-drift guard was pinned after shipping uncovered."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    old = (
        '      if (CONFIRM_ACTIONS[key] && !dividerInserted && controlRendered > 0) {\n'
        '        var divider = document.createElement("div");\n'
        '        divider.className = "menu-divider";\n'
        '        menu.appendChild(divider);\n'
        '        dividerInserted = true;\n'
        '      }\n'
        '      if (!CONFIRM_ACTIONS[key]) { controlRendered++; }\n'
    )
    new = '      if (!CONFIRM_ACTIONS[key]) { controlRendered++; }\n'
    assert old in SOURCE_INDEX_HTML, "divider-insertion code not found — page changed shape"
    broken = SOURCE_INDEX_HTML.replace(old, new, 1)
    assert broken != SOURCE_INDEX_HTML, "mutation was a no-op"

    proc = _drive_controls(
        node_bin, tmp_path, broken, "menu_grouping_divider", name="broken-divider.html",
    )
    assert proc.returncode != 0, (
        "harness passed a page with no divider between the menu groups"
    )


def test_the_notice_is_a_floating_toast_not_an_in_flow_banner():
    """Notices must not shift the page.

    As an in-flow element the notice appeared and vanished 3.5s later,
    pushing everything below it down and then yanking it back — so tapping
    Kill made the list jump under your finger just as you read the result.
    Pinned here because the fix is entirely CSS: a future edit that drops
    `position: fixed` would silently reintroduce the shift with every test
    still green.
    """
    from aipager.miniapp.static import INDEX_HTML

    start = INDEX_HTML.index("#notice {")
    block = INDEX_HTML[start:INDEX_HTML.index("}", start)]
    assert "position: fixed" in block, "notice is back in normal flow"
    assert "display: none" not in block, (
        "display toggling defeats both the transition and the fixed layout"
    )
    # The toast has to sit above the confirm dialog (60) and its backdrop
    # (50): 'Session killed.' answers an action taken inside that dialog.
    zline = [ln for ln in block.splitlines() if "z-index" in ln]
    assert zline, "notice has no z-index — it can render behind the dialog"
    assert int(zline[0].split(":")[1].strip().rstrip(";")) > 60


def test_showNotice_toggles_a_class_rather_than_inline_display():
    """The JS half of the same guarantee — setting style.display would
    override the stylesheet and put the toast back in flow."""
    from aipager.miniapp.static import INDEX_HTML

    start = INDEX_HTML.index("function showNotice(")
    # Slice to the end of the function, not a fixed byte count: a fixed
    # 900 broke the moment showNotice grew a `kind` parameter, and a test
    # that silently stops covering the line it names is worse than none.
    body = INDEX_HTML[start:INDEX_HTML.index("function apiFetch(", start)]
    assert 'classList.add("is-visible")' in body
    # Match the ASSIGNMENT, not the words: the function's own comment
    # explains why `el.style.display` is not used, and a substring check
    # trips over that explanation. (This project has done exactly this
    # before — a CSS comment warning about an escape contained the escape.)
    assert "style.display =" not in body, "showNotice sets inline display again"
    assert "style.display=" not in body


def test_the_toast_carries_an_outcome_icon_and_colour():
    """A toast should read as success or failure before the words do.

    The icon is built in the DOM rather than via CSS `content:` on purpose:
    a CSS escape in this same non-raw Python stylesheet string was once
    mangled and rendered as the literal text "F480" on screen.
    """
    from aipager.miniapp.static import INDEX_HTML

    start = INDEX_HTML.index("function showNotice(")
    body = INDEX_HTML[start:INDEX_HTML.index("function apiFetch(", start)]
    assert 'createElement("span")' in body, "icon is not a DOM node"
    assert "✓" in body and "!" in body, "no success/failure glyphs"
    # The message itself must never be interpolated as markup — server
    # `detail` strings reach this function verbatim.
    assert "innerHTML" not in body, "server detail could be treated as markup"

    for cls in ("#notice.toast-ok", "#notice.toast-err", "#notice.toast-info"):
        assert cls in INDEX_HTML, f"{cls} has no styling"


def test_every_notice_states_whether_it_worked():
    """A toast with no kind falls back to neutral, which is right for a
    genuinely neutral message but wrong for an outcome. Pin that the
    outcome-bearing call sites actually say which they are, so a new one
    added later without a kind stands out here rather than shipping as a
    grey 'i' after a failed action."""
    from aipager.miniapp.static import INDEX_HTML

    for phrase, kind in [
        # The page holds keys (multilingual phase 4): each call site names
        # the sentence by its key.
        ('t("ui.settings.saved")', "ok"),
        # Was "... server — nothing changed.": the page carries no em
        # dash (operator text rule, roadmap 8.44).
        ('t("ui.action.unreachable")', "err"),
        ('t("ui.rename.failed")', "err"),
    ]:
        idx = INDEX_HTML.index(phrase)
        tail = INDEX_HTML[idx:idx + 120]
        assert f'"{kind}"' in tail, f"{phrase} is not classified as {kind}"


# ----- Settings -> Updates (admin self-update, roadmap 8.36) ------------------

def _drive_smoke(node_bin, tmp_path, html, scenario):
    page = tmp_path / f"{scenario}.html"
    page.write_text(html, encoding="utf-8")
    return subprocess.run(
        [node_bin, str(HARNESS), str(page), scenario],
        capture_output=True, text=True, timeout=60,
    )


def test_updates_block_hidden_without_can_update(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "updates_hidden")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: no can_update -> updates block hidden" in proc.stdout


def test_updates_block_renders_one_check_button_and_looks_nothing_up(node_bin, tmp_path):
    """Roadmap 8.43 (operator decision 2026-09-25): opening Settings shows
    ONE "Check for updates" button and asks only for the running job; no
    version lookup until the button is tapped. Replaces the 8.36 test that
    pinned the three always-on buttons (Update Claude Code / Update aipager
    / Both)."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "updates_render")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: can_update -> one Check for updates button, no version lookup" in proc.stdout


def test_updates_check_then_one_update_button_posts_start(node_bin, tmp_path):
    """Tap Check, see the Checking… state, the result lines and ONE button
    for only the product that has an update, then tap it: the requests are
    exactly GET /api/update, POST check, POST start {"kind": "claude"}."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "updates_check_then_update")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: Check -> Checking… -> lines + one button -> POST start" in proc.stdout


def test_updates_check_with_an_aipager_update_shows_the_restart_note(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "updates_check_aipager")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: aipager newer -> one Update aipager button + restart note" in proc.stdout


def test_updates_check_with_nothing_newer_offers_no_update(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "updates_check_nothing_newer")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: nothing newer -> summary, no button, the head checks again" in proc.stdout


@pytest.mark.parametrize("scenario, ok", [
    ("updates_auto_offer", "ok: opening Settings -> checked -> newer -> the big button"),
    ("updates_auto_current", "ok: opening Settings -> checked -> up to date -> one quiet line"),
    ("updates_auto_quiet",
     "ok: updates_auto_quiet -> a failed automatic check stays quiet, a tapped one says so"),
    ("updates_auto_offline",
     "ok: updates_auto_offline -> a failed automatic check stays quiet, a tapped one says so"),
    ("updates_auto_conflict",
     "ok: updates_auto_conflict -> a failed automatic check stays quiet, a tapped one says so"),
    ("updates_auto_throttle", "ok: one automatic check per ten minutes, a tap always checks"),
    ("updates_auto_during_job", "ok: updates_auto_during_job -> no automatic check"),
    ("updates_auto_during_restart", "ok: updates_auto_during_restart -> no automatic check"),
])
def test_opening_settings_checks_for_updates_by_itself(node_bin, tmp_path, scenario, ok):
    """The Settings tab checks for updates when it is opened: the big
    button only for a newer version, one quiet line when up to date,
    nothing at all when the check fails, at most once per ten minutes, and
    never while an update runs or aipager restarts."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, scenario)
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert ok in proc.stdout, proc.stdout


def test_restart_now_stays_while_a_check_is_asked(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, "updates_waiting_check")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: waiting banner -> Restart now stays while checking" in proc.stdout


def test_the_updates_card_is_first_on_the_settings_tab():
    from aipager.miniapp.static import INDEX_HTML

    start = INDEX_HTML.index('<section id="view-settings"')
    section = INDEX_HTML[start:INDEX_HTML.index("</section>", start)]
    ids = re.findall(r'<[a-z0-9]+ id="([^"]+)"', section)[1:]   # past the section's own
    assert ids[0] == "updates-block", ids[:3]
    assert ids.index("updates-block") < ids.index("settings-app-language")


_IN_PLACE_CONFIRM = "Update aipager? Afterwards, tap Restart now to run the new version."
_AUTO_CONFIRM = "Update aipager? aipager restarts when no turn is running."
_STEPS_CONFIRM = ("Update aipager? aipager can't restart itself here, so the steps to restart it "
                  "show once the update is installed.")


@pytest.mark.parametrize("scenario, want", [
    ("updates_confirm_in_place", _IN_PLACE_CONFIRM),
    ("updates_confirm_systemd", _AUTO_CONFIRM),
    # A fail-closed plan (KillMode unsafe, MainPID mismatch, no exec target):
    # the job ends with the steps to restart by hand, never a restart.
    ("updates_confirm_manual_steps", _STEPS_CONFIRM),
    # A payload without restart_auto / restart_in_place keeps the old text.
    ("updates_confirm_legacy", _AUTO_CONFIRM),
], ids=["in-place", "systemd", "manual-steps", "legacy"])
def test_the_update_confirm_says_what_the_job_ends_with(node_bin, tmp_path, scenario, want):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, scenario)
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    (line,) = [ln for ln in proc.stdout.splitlines() if ln.startswith("ok: confirm -> ")]
    shown = line[len("ok: confirm -> "):]
    assert shown == want
    assert ("Restart now" in shown) is (want == _IN_PLACE_CONFIRM)


def test_updates_403_hides_block_not_expired(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "updates_forbidden")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: 403 -> updates block hidden, app not expired" in proc.stdout


def test_updates_poll_only_while_a_job_runs(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "updates_poll_running")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: running job -> polls every 3 s, no check or start buttons" in proc.stdout


def test_updates_stop_polling_once_the_job_finished(node_bin, tmp_path):
    """Roadmap 8.43: a finished job brings back "Check for updates" (was:
    the three start buttons, retired by the operator's 2026-09-25 request)."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "updates_no_poll_terminal")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: finished job -> no poll, Check for updates back" in proc.stdout


def test_updates_offer_nothing_while_a_restart_is_pending(node_bin, tmp_path):
    """Review rev-iter1-001: the pending restart holds the update lock, so
    the block must not re-offer Update buttons in that window."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "updates_restart_pending")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: pending restart -> no buttons, no poll" in proc.stdout


def test_updates_restart_shows_loading_then_the_new_version(node_bin, tmp_path):
    """Roadmap 8.45: after "installed, restarting…" the block shows a
    spinner reading "Restarting aipager…" (never a countdown), rides out
    the daemon being down (a failed fetch, the tunnel's 502 page) with a
    growing poll interval, and ends on "Updated to 0.7.18" plus the
    re-adopted count once the new daemon has it."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "updates_restart_back")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: restarting -> down/502 tolerated -> Updated to 0.7.18 + count" in proc.stdout


def test_updates_restart_gives_up_after_two_minutes(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "updates_restart_give_up")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: never back -> gives up after ~2 min with reopen hint" in proc.stdout


def test_updates_restart_on_a_quick_tunnel_says_reopen(node_bin, tmp_path):
    """A managed quick tunnel gets a new hostname every run (seen live on
    2026-09-25), so the old page can never reach the new daemon: once the
    old one stops answering, say so instead of spinning."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "updates_restart_tunnel")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: quick tunnel gone -> reopen the app, no spinning" in proc.stdout


def test_updates_restart_hanging_polls_time_out_and_say_reopen(node_bin, tmp_path):
    """2026-10-15: a fetch to the quick tunnel's dead hostname can hang
    instead of failing (a phone's WebView). Each poll has its own time
    limit and counts as down past it, so the page says "reopen" within
    seconds, with its Close the app button.

    Mutation: drop the poll's time limit and the first hanging poll
    freezes the watch until the give-up."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "updates_restart_hang_tunnel")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: hanging polls time out -> reopen the app" in proc.stdout


def test_updates_restart_stuck_polls_give_up_on_time(node_bin, tmp_path):
    """A poll that never settles at all (it ignores the abort too): the
    give-up watchdog ends the watch at exactly the give-up time, and an
    answer that arrives after that does not restart the watch.

    Mutations: drop the watchdog and the watch ends later, at a poll;
    drop the ended-watch guard and the late answer changes the page."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "updates_restart_stuck")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: stuck polls -> gives up on time, late answer ignored" in proc.stdout


def test_updates_restart_stuck_poll_on_a_quick_tunnel_says_reopen(node_bin, tmp_path):
    """The watchdog's own ending follows the tunnel: "reopen" when this
    page's address dies with the restart.

    Mutation: end the watchdog with "slow" always and this says "Still
    restarting"."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "updates_restart_stuck_tunnel")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: stuck poll on a quick tunnel -> reopen at the give-up" in proc.stdout


# ---- a restart the page never saw scheduled (2026-10-15) --------------------
# aipager restarted within one poll of "checking the installed version", and
# the view froze there for good: one failed job poll ended the polling.

@pytest.mark.parametrize("scenario,ok", [
    ("updates_verify_dead_tunnel", "ok: verifying -> host gone -> reopen the app"),
    ("updates_verify_hang", "ok: verifying -> job poll hangs -> times out -> restart watch"),
    ("updates_verify_same_daemon_done",
     "ok: verifying -> one lost poll -> same daemon done -> job view"),
    ("updates_verify_blip",
     "ok: verifying -> one lost poll -> same daemon verifying -> polling again"),
    ("updates_upgrading_blip",
     "ok: upgrading -> lost polls retried with backoff -> polling goes on"),
    ("updates_installed_dead_tunnel", "ok: installed -> host gone -> reopen the app"),
    ("updates_chat_switch_lost_poll",
     "ok: chat switched -> the old chat's lost poll does nothing"),
    ("updates_done_lost_poll", "ok: finished job -> lost poll -> no retry"),
    ("updates_start_lost_poll", "ok: start -> first job poll lost -> retried"),
    ("updates_double_load", "ok: two answers close together -> one poll loop"),
    ("updates_verify_blip_then_gone",
     "ok: verifying -> blip -> back -> host gone -> reopen the app"),
    ("updates_restart_now_lost_poll",
     "ok: Restart now from a check -> lost poll -> reopen the app"),
], ids=["dead-tunnel", "hang", "same-daemon-done", "verify-blip", "upgrading-blip",
        "installed-dead-tunnel", "chat-switch", "done-lost-poll", "start-lost-poll",
        "double-load", "blip-then-gone", "restart-now-lost-poll"])
def test_a_lost_job_poll_never_freezes_the_update_view(node_bin, tmp_path, scenario, ok):
    """Mutations: drop the hand-over to the restart watch (or its
    installed-upgrading half) and a dead tunnel freezes on the last step;
    drop the job poll's time limit and the hang does; drop the retry, the
    doubling gap or its reset after a good answer and the blip fails; drop
    the resumed polling and the same daemon's later steps are never shown;
    drop the chat-switch check and the old chat's lost poll starts a watch;
    drop the finished-job check and a done job is polled forever; forget
    the job a start returned and its lost first poll stops the polling;
    drop the stop before a new poll and two loops run at once; keep only
    the job on a hand-back, drop the tunnel flag a check carries, or keep
    only the job when a start is merged, and a later restart on a quick
    tunnel ends on "still restarting" instead of "reopen"."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, scenario)
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert ok in proc.stdout


def test_updates_restart_back_on_the_old_version_says_so(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "updates_restart_wrong_version")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: back on the old version -> says so, not Updated" in proc.stdout


def test_updates_restart_refused_sign_in_says_reopen(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "updates_restart_refused")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: 401 after restart -> reopen the app" in proc.stdout


def test_updates_restart_waits_for_the_old_daemons_watchdog(node_bin, tmp_path):
    """Review rev-iter1-001: a restart that never happens is reported by
    the old daemon at 125 s; the page must not give up before that."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "updates_restart_watchdog_late")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: watchdog at 125 s -> the job's own outcome, not Still restarting" \
        in proc.stdout


def test_updates_restart_that_never_happened_shows_the_job(node_bin, tmp_path):
    """The old daemon's watchdog gives up on a restart that did not happen:
    the watch hands back to the job's own outcome."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "updates_restart_watchdog")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: restart never happened -> the job's own outcome" in proc.stdout


def test_updates_start_refused_while_shutting_down_says_so(node_bin, tmp_path):
    """Review rev-iter2-002: a start during a daemon shutdown is a 503
    ``shutting_down``, and the page tells the admin why."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "updates_shutting_down")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: 503 shutting_down -> notice says aipager is shutting down" in proc.stdout


# ===== Settings tab: chat-wide preferences (roadmap 8.40) =================
#
# `savePreference` lost its `saveSeq` declaration in 6a82ec5 and every tap
# on the Settings tab threw ReferenceError before the fetch — shipped from
# 0.7.0 on. The per-session flow above never touched this handler.

def test_settings_tab_tap_sends_the_put_and_paints_optimistically(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, "scope_save")
    assert proc.returncode == 0, (
        f"settings-tab save failed when driven:\nstdout: {proc.stdout}\n"
        f"stderr: {proc.stderr}"
    )
    assert "ok: scope tap -> PUT /api/preferences/answer_length -> optimistic -> saved" \
        in proc.stdout, proc.stdout


def test_the_appearance_group_shows_its_colours_and_saves(node_bin, tmp_path):
    """Button colours: a section of their own after the chat's preferences
    (which hold none of them), each colour with its dot (Allow and Deny
    with a two-colour one), and a tap saves through
    /api/appearance/<field>."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, "appearance_save")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: appearance group -> dots -> PUT /api/appearance/stop -> saved" in proc.stdout


def test_the_appearance_section_starts_hidden():
    """No Appearance heading before the chat's colours arrive, not even
    before the page's script runs."""
    from aipager.miniapp.static import INDEX_HTML

    tag = re.search(r'<div id="settings-appearance"[^>]*>', INDEX_HTML).group(0)
    assert re.search(r"\shidden[\s>]", tag), tag


def test_a_failed_colour_save_shows_the_stored_colour_again(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, "appearance_save_fails")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: appearance tap -> PUT /api/appearance/stop -> restored on failure" in proc.stdout


@pytest.mark.parametrize("scenario, ok", [
    ("appearance_read_only", "ok: appearance read-only -> every colour disabled"),
    ("appearance_superseded_fails", "ok: appearance_superseded_fails -> the last tap stands"),
    ("appearance_superseded_ok", "ok: appearance_superseded_ok -> the last tap stands"),
    ("appearance_chat_switch", "ok: appearance_chat_switch -> the old chat's save does nothing"),
    ("appearance_chat_switch_fails",
     "ok: appearance_chat_switch_fails -> the old chat's save does nothing"),
    ("appearance_gone_empty", "ok: appearance_gone_empty -> no Appearance section"),
    ("appearance_gone_absent", "ok: appearance_gone_absent -> no Appearance section"),
])
def test_colour_saves_answered_late_never_show_a_stale_colour(node_bin, tmp_path, scenario, ok):
    """A chat the viewer may not change offers no colour and says why; an
    earlier tap's late answer (a failure or a success) never undoes the
    later tap; after a chat switch the old chat's colours leave the screen
    at once, and a save answered late never shows in the new chat; no
    colours from the server, no Appearance section."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, scenario)
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert ok in proc.stdout, proc.stdout


def test_the_harness_detects_a_failed_colour_save_that_keeps_the_new_colour(
    node_bin, tmp_path,
):
    """Guard the guard: without the rollback a failed write must fail the
    scenario, not leave a colour on screen the chat does not have."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    broken = SOURCE_INDEX_HTML.replace("if (now) { now.values[field] = previous; }", "", 1)
    assert broken != SOURCE_INDEX_HTML, "rollback code not found - page changed shape"
    proc = _drive_controls(
        node_bin, tmp_path, broken, "appearance_save_fails", name="broken-ap-rollback.html",
    )
    assert proc.returncode != 0, "harness passed a colour kept after a failed save"


def test_settings_tab_failed_put_restores_the_previous_value(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, "scope_save_fails")
    assert proc.returncode == 0, (
        f"settings-tab failed-save scenario failed:\nstdout: {proc.stdout}\n"
        f"stderr: {proc.stderr}"
    )
    assert "ok: scope tap -> PUT /api/preferences/answer_length -> optimistic -> " \
        "restored on failure" in proc.stdout, proc.stdout


@pytest.mark.parametrize("scenario", ["scope_save", "scope_save_fails"])
def test_the_harness_detects_the_missing_save_seq(node_bin, tmp_path, scenario):
    """Guard the guard: the exact shipped bug — no `saveSeq` declaration —
    must fail both Settings-tab scenarios."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    broken = SOURCE_INDEX_HTML.replace("var saveSeq = Object.create(null);", "", 1)
    assert broken != SOURCE_INDEX_HTML, "saveSeq declaration not found — page changed shape"

    proc = _drive_controls(
        node_bin, tmp_path, broken, scenario, name="broken-saveseq.html",
    )
    assert proc.returncode != 0, (
        "harness passed a Settings tab whose save handler throws on every tap"
    )


def test_the_harness_detects_a_failed_put_that_keeps_the_optimistic_value(
    node_bin, tmp_path,
):
    """Guard the guard: drop the rollback and a failed write must fail the
    scenario rather than leave a button that lies about what is stored."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    broken = SOURCE_INDEX_HTML.replace("settingsData.values[field] = previous;", "", 1)
    assert broken != SOURCE_INDEX_HTML, "rollback code not found — page changed shape"

    proc = _drive_controls(
        node_bin, tmp_path, broken, "scope_save_fails", name="broken-rollback.html",
    )
    assert proc.returncode != 0, (
        "harness passed a Settings tab that keeps an unsaved value after a failed PUT"
    )


# ===== Settings tab: the viewer's App language (multilingual) =============

@pytest.mark.parametrize("scenario, ok", [
    ("app_language", "ok: app language tap -> PUT /api/app-language -> confirmed"),
    ("app_language_fails",
     "ok: app language tap -> PUT /api/app-language -> restored on failure"),
    ("app_language_absent", "ok: no app_language -> nothing rendered"),
])
def test_app_language_row_saves_and_confirms(node_bin, tmp_path, scenario, ok):
    """Above the chat's preferences, never disabled (personal, not an
    admin's), saved with an optimistic PUT to /api/app-language, the
    server's confirmation shown as a toast, the old value back on a
    failure; a page fed an older payload shows nothing."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, scenario)
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert ok in proc.stdout, proc.stdout


def test_the_harness_detects_a_broken_app_language_put(node_bin, tmp_path):
    """Guard the guard: a wrong PUT URL fails the scenario, even one the
    stub would answer exactly as the right one (its path ignores a query)."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    broken = SOURCE_INDEX_HTML.replace('fetch("/api/app-language"', 'fetch("/api/app-language?x=1"',
                                1)
    assert broken != SOURCE_INDEX_HTML, "the App language PUT not found - page changed shape"
    proc = _drive_controls(node_bin, tmp_path, broken, "app_language",
                           name="broken-app-language.html")
    assert proc.returncode != 0


# ===== em dashes in server strings (roadmap 8.44) ==========================

def test_the_harness_detects_a_reason_shown_with_its_em_dash(node_bin, tmp_path):
    """Guard the guard for plain(): the page shows server reasons (shared
    with the chat, where they keep their em dash) with " - " instead. Drop
    the normalisation on the menu note and the no-transcript scenario,
    which compares against plain(NO_TRANSCRIPT_REASON), must fail."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    broken = SOURCE_INDEX_HTML.replace(
        "          note.textContent = plain(entry.reason);",
        "          note.textContent = entry.reason;", 1,
    )
    assert broken != SOURCE_INDEX_HTML, "menu-note normalisation not found"

    proc = _drive_controls(
        node_bin, tmp_path, broken, "resume_gone_no_transcript",
        name="broken-plain.html",
    )
    assert proc.returncode != 0, (
        "harness passed a page that shows a server reason with its em dash"
    )


def test_the_harness_detects_a_model_reason_shown_with_its_em_dash(node_bin, tmp_path):
    """Same guard for the model control's disabled reason."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    old = ('    setNote("detail-model-note",\n'
           '            view === "on" && state && !state.available ? plain(state.reason || "") : "");')
    assert SOURCE_INDEX_HTML.count(old) == 1
    broken = SOURCE_INDEX_HTML.replace(
        old, old.replace('plain(state.reason || "")', '(state.reason || "")'), 1,
    )
    assert broken != SOURCE_INDEX_HTML, "model-note normalisation not found"

    proc = _drive_controls(
        node_bin, tmp_path, broken, "model_busy", name="broken-plain-model.html",
    )
    assert proc.returncode != 0, (
        "harness passed a page that shows the model reason with its em dash"
    )


# ===== the lantern grid and Answer in chat (roadmap 8.44) ==================

@pytest.mark.parametrize("scenario, expected", [
    ("grid_render", "ok: grid -> 2 beacons, 3 lanterns, 3 on the shelf, pulse sentence"),
    ("grid_tasks", "ok: grid -> waiting for its agents reads its count, lit, counted working"),
    ("detail_tasks", "ok: session page -> Waiting for 2 agents, working, lit ring"),
    ("grid_tasks_recount",
     "ok: grid -> a recount moves the tile word 2 agents, 1 agent, 3 agents"),
    ("detail_tasks_recount", "ok: session page -> the state line follows the count"),
    ("grid_keyed", "ok: a changed poll reuses the tile and moves its ring"),
    ("grid_unchanged", "ok: an unchanged poll touches nothing"),
    ("grid_reorder", "ok: reorder moves the same tiles, no FLIP without its APIs"),
    ("grid_reorder_flip", "ok: reorder animates with one requestAnimationFrame"),
    ("grid_empty", "ok: empty grid -> empty state with one New session button"),
    ("grid_expired", "ok: expired -> no New session button"),
    ("grid_empty_then_expired", "ok: empty grid then 401 -> no New session button"),
    ("grid_empty_then_offline", "ok: empty grid then offline -> no New session button"),
    ("answer_single", "ok: answer -> POST /api/sessions/alpha/answer -> close"),
    ("answer_multi", "ok: answer with two waiting -> stays and says Sent to the chat"),
    ("answer_double", "ok: a double tap sends one request"),
    ("answer_409", "ok: a refused answer shows the server's reason, plain"),
    ("answer_403", "ok: 403 -> can't answer here, app not expired"),
    ("answer_viewer", "ok: viewer -> Answer in chat disabled with a reason"),
    ("detail_answer",
     "ok: session page -> Answer in chat -> POST /api/sessions/alpha/answer"),
])
def test_lantern_grid_and_answer_scenarios(node_bin, tmp_path, scenario, expected):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, scenario)
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert expected in proc.stdout, proc.stdout


# Guard the guard for each mechanism above: break it in the page and the
# scenario that names it must fail.
_GRID_MUTANTS = [
    # Roadmap 8.121 (guard 8): a session waiting for its own agents is
    # counted with working and its lamp is lit.
    pytest.param(
        '      var st = s.status === "tasks" ? "busy" : s.status;',
        "      var st = s.status;",
        "grid_tasks", id="tasks-counted-working"),
    pytest.param(
        '  function isWorking(status) { return status === "busy" || status === "tasks"; }',
        '  function isWorking(status) { return status === "busy"; }',
        "grid_tasks", id="tasks-lamp-lit"),
    pytest.param(
        '    var word = s.status === "tasks" ? tasksWord(s) : stateWord(s.status);',
        "    var word = stateWord(s.status);",
        "grid_tasks", id="tasks-tile-word"),
    pytest.param(
        '    if (d.status === "tasks") { return tasksLine(d); }',
        "",
        "detail_tasks", id="tasks-state-line"),
    pytest.param(
        '    return tn("ui.state_line.tasks_agents", Number(d.job_agents) || 0);',
        '    return tn("ui.state_line.tasks_agents", 2);',
        "detail_tasks_recount", id="tasks-state-line-count"),
    pytest.param(
        "      if (item) { update(item, s); } else { item = map[s.label] = build(s); }",
        "      item = map[s.label] = build(s);",
        "grid_keyed", id="keyed-reuse"),
    pytest.param(
        "  function canFlip(sample) {",
        "  function canFlip(sample) { return true;",
        "grid_reorder", id="flip-feature-check"),
    pytest.param(
        '    if (sig === gridSig) { return; }     // nothing on screen would change',
        "",
        "grid_unchanged", id="unchanged-poll-gate"),
    pytest.param(
        '        if (others <= 1 && tg && typeof tg.close === "function") {',
        '        if (tg && typeof tg.close === "function") {',
        "answer_multi", id="close-only-when-alone"),
    pytest.param(
        '    postSessionAction(label, "answer", "POST").then(function (r) {',
        '    apiFetch("/api/sessions/" + encodeURIComponent(label) + "/answer")'
        '.then(function (r) {',
        "answer_403", id="answer-not-through-apiFetch"),
    pytest.param(
        "    if (answering[label]) { return; }     // one request per tap, never two\n",
        "",
        "answer_double", id="in-flight-guard"),
    pytest.param(
        "    b.answer.disabled = !gridCanAct || !!answering[s.label];",
        "    b.answer.disabled = false;",
        "answer_viewer", id="viewer-disabled"),
    pytest.param(
        "    setText(b.summary, plain(s.waiting_summary) ||",
        "    setText(b.summary, s.waiting_summary ||",
        "grid_render", id="tray-summary-plain"),
    pytest.param(
        "      if (s.status === \"waiting\") { waiting.push(s); }",
        "      if (false) { waiting.push(s); }",
        "grid_render", id="waiting-to-the-tray"),
    pytest.param(
        '    unreachable = state === "offline" || state === "expired";',
        '    unreachable = false;',
        "grid_expired", id="no-new-session-while-expired"),
    pytest.param(
        "    document.getElementById(\"new-session-btn\").hidden = unreachable || gridEmpty;",
        "    document.getElementById(\"new-session-btn\").hidden = unreachable;",
        "grid_empty", id="one-new-session-when-empty"),
    pytest.param(
        '    document.getElementById("empty-state").hidden = !gridEmpty || unreachable;',
        '    document.getElementById("empty-state").hidden = !gridEmpty;',
        "grid_empty_then_expired", id="no-empty-state-while-expired"),
    pytest.param(
        '    document.getElementById("empty-state").hidden = !gridEmpty || unreachable;',
        '    document.getElementById("empty-state").hidden = !gridEmpty;',
        "grid_empty_then_offline", id="no-empty-state-while-offline"),
]


@pytest.mark.parametrize("old, new, scenario", _GRID_MUTANTS)
def test_the_grid_harness_detects_a_broken_mechanism(node_bin, tmp_path, old, new, scenario):
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    assert SOURCE_INDEX_HTML.count(old) == 1, f"mutation site not found once: {old!r}"
    broken = SOURCE_INDEX_HTML.replace(old, new, 1)
    proc = _drive_smoke(node_bin, tmp_path, broken, scenario)
    assert proc.returncode != 0, (
        f"harness passed a page with {old!r} broken\nstdout: {proc.stdout}"
    )


# The agent count is in both change checks, so a tile follows an agent
# ending even when nothing else on the row moved. The count is dropped from
# each check on its own, and the scenario must fail on the stale tile word
# it names, not on a crash.
_GRID_SIG = '              pctOf(s), s.cost_usd, s.project, s.job_agents].join("|");'
_TILE_SIG = ('    var sig = [s.label, s.status, pct, s.model, s.cost_usd, s.project,\n'
             '               s.job_agents].join("|");')
_AGENTS_STALE = 'FAIL: 1 agents left, tile word: "waiting for 2 agents"'
_COUNT_SIGNATURE_MUTANTS = [
    pytest.param(
        _GRID_SIG,
        '              pctOf(s), s.cost_usd, s.project].join("|");',
        _AGENTS_STALE, id="tasks-counts-in-grid-signature"),
    pytest.param(
        _TILE_SIG,
        '    var sig = [s.label, s.status, pct, s.model, s.cost_usd, s.project].join("|");',
        _AGENTS_STALE, id="tasks-counts-in-tile-signature"),
]


@pytest.mark.parametrize("old, new, reason", _COUNT_SIGNATURE_MUTANTS)
def test_the_grid_harness_detects_a_count_missing_from_a_change_check(
        node_bin, tmp_path, old, new, reason):
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    assert SOURCE_INDEX_HTML.count(old) == 1, f"mutation site not found once: {old!r}"
    broken = SOURCE_INDEX_HTML.replace(old, new, 1)
    proc = _drive_smoke(node_bin, tmp_path, broken, "grid_tasks_recount")
    assert proc.returncode != 0, (
        f"harness passed a page with {old!r} broken\nstdout: {proc.stdout}"
    )
    assert reason in proc.stderr, f"failed for another reason\nstderr: {proc.stderr}"


def test_the_harness_rejects_a_fetch_outside_the_api(node_bin, tmp_path):
    """The page may only talk to /api/ on its own origin. Point one fetch
    somewhere else and even an unrelated, passing scenario must fail."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    old = '      apiFetch("/api/sessions")\n'
    assert SOURCE_INDEX_HTML.count(old) == 1
    broken = SOURCE_INDEX_HTML.replace(old, '      apiFetch("/elsewhere/sessions")\n', 1)
    proc = _drive_smoke(node_bin, tmp_path, broken, "settings")
    assert proc.returncode != 0, proc.stdout
    assert "outside /api/" in proc.stderr


# ===== the session page (roadmap 8.44) ====================================

@pytest.mark.parametrize("scenario, expected", [
    ("detail_activity", "ok: session page -> ring, state line, 4 beads, running last"),
    ("detail_quick_stop", "ok: quick stop -> one POST /api/sessions/dev/stop"),
    ("detail_quick_resume", "ok: quick resume -> one POST /api/sessions/dev/resume"),
    ("detail_unchanged", "ok: an unchanged detail poll touches nothing"),
    # A session in Claude Code's background (claude-background-sessions).
    ("bg_quick_bringback", "ok: quick bringback -> one POST /api/sessions/dev/bringback"),
    ("bg_menu", "ok: background menu -> bringback, stop, kill, restart"),
    ("bg_busy_asks_in_app", "ok: a busy job asks in the app, then one POST with force"),
    ("bg_busy_leave_it", "ok: Leave it closes the question and sends nothing"),
    ("bg_restart_busy_asks",
     "ok: a busy job's restart asks in the app, then restart with force"),
    ("bg_perms_busy_asks",
     "ok: a busy job's mode switch asks in the app, then the same mode with force"),
])
def test_session_page_scenarios(node_bin, tmp_path, scenario, expected):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, scenario)
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert expected in proc.stdout, proc.stdout


_DETAIL_MUTANTS = [
    pytest.param(
        '    var tools = (data.timeline || []).filter(function (r) { return r.kind === "tool"; });',
        "    var tools = data.timeline || [];",
        "detail_activity", id="beads-are-tools-only"),
    pytest.param(
        "    var recent = tools.slice(-8);",
        "    var recent = tools.slice(0, 2);",
        "detail_activity", id="beads-are-the-latest"),
    pytest.param(
        "      prev.innerHTML = escapeHtml(data.last_message)",
        "      prev.innerHTML = String(data.last_message)",
        "detail_activity", id="reply-escaped"),
    pytest.param(
        '      : (a.stop && a.stop.available) ? "stop"',
        '      : (a.stop) ? "kill"',
        "detail_quick_stop", id="quick-is-stop"),
    pytest.param(
        '    var key = (a.bringback && a.bringback.available) ? "bringback"',
        '    var key = (a.bringback && a.bringback.available) ? "restart"',
        "bg_quick_bringback", id="quick-is-bringback"),
    pytest.param(
        '      if (r.status === 409 && r.data && r.data.error === "bg_busy" && r.data.can_force &&',
        '      if (false &&',
        "bg_busy_asks_in_app", id="bg-busy-asks"),
    pytest.param(
        '      onConfirm: function () { runDetailAction(label, action, mode, true); }',
        '      onConfirm: function () { runDetailAction(label, action, mode, false); }',
        "bg_busy_asks_in_app", id="bg-busy-forces"),
    pytest.param(
        '      onConfirm: function () { runDetailAction(label, action, mode, true); }',
        '      onConfirm: function () { runDetailAction(label, "bringback", mode, true); }',
        "bg_restart_busy_asks", id="bg-busy-same-action"),
    pytest.param(
        '    var body = action === "perms" ? (force ? { mode: mode, force: true } : { mode: mode })',
        '    var body = action === "perms" ? { mode: mode }',
        "bg_perms_busy_asks", id="bg-perms-forces"),
    pytest.param(
        '      onConfirm: function () { runDetailAction(label, action, mode, true); }',
        '      onConfirm: function () { runDetailAction(label, action, null, true); }',
        "bg_perms_busy_asks", id="bg-perms-keeps-mode"),
    pytest.param(
        '    bodyEl.hidden = !opts.body;   // a question alone has no body',
        '',
        "bg_busy_asks_in_app", id="bg-question-no-body"),
    pytest.param(
        '      confirmLabel: t("ui.btn.bg_force"), cancelLabel: t("ui.btn.bg_leave"),',
        '      confirmLabel: t("ui.btn.bg_force"),',
        "bg_busy_leave_it", id="bg-leave-it-label"),
    pytest.param(
        '    if (detailChanged("facts", [data.facts, data.status, data.context_pct])) '
        '{ renderFacts(data); }',
        "    renderFacts(data);",
        "detail_unchanged", id="detail-section-gate"),
]


@pytest.mark.parametrize("old, new, scenario", _DETAIL_MUTANTS)
def test_the_session_page_harness_detects_a_broken_mechanism(
        node_bin, tmp_path, old, new, scenario):
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    assert SOURCE_INDEX_HTML.count(old) == 1, f"mutation site not found once: {old!r}"
    broken = SOURCE_INDEX_HTML.replace(old, new, 1)
    proc = _drive_smoke(node_bin, tmp_path, broken, scenario)
    assert proc.returncode != 0, (
        f"harness passed a page with {old!r} broken\nstdout: {proc.stdout}"
    )


# ===== new-session quick chips (roadmap 8.44) ==============================

def test_the_quick_chips_choose_exactly_what_their_rows_choose(node_bin, tmp_path):
    """"Recent" offers the directories behind the grid's sessions, newest
    first; "Suggested" offers the catalog models that carry a hint. A chip
    selects through the same path as its group row, and the create
    request carries what the chips chose."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_form(node_bin, tmp_path, INDEX_HTML, "chips.html", scenario="chips")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: Recent chip -> proj, Suggested chip -> Opus, POST carries both" \
        in proc.stdout, proc.stdout


@pytest.mark.parametrize("old, new", [
    pytest.param("                 pick: function () { pickCwd(d); } };",
                 "                 pick: function () {} };", id="dir-chip-wiring"),
    pytest.param("                   pick: function () { pickModel(m.label); } };",
                 "                   pick: function () {} };", id="model-chip-wiring"),
    pytest.param("    return ranked.slice(0, 4);", "    return dirs.slice(0, 4);",
                 id="recent-order"),
    pytest.param("      ((newOptions && newOptions.models) || []).filter(function (m) { return !!m.hint; })",
                 "      ((newOptions && newOptions.models) || [])",
                 id="suggested-have-hints"),
])
def test_the_form_harness_detects_broken_chips(node_bin, tmp_path, old, new):
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    assert SOURCE_INDEX_HTML.count(old) == 1, f"mutation site not found once: {old!r}"
    broken = SOURCE_INDEX_HTML.replace(old, new, 1)
    proc = _drive_form(node_bin, tmp_path, broken, "broken-chips.html", scenario="chips")
    assert proc.returncode != 0, f"harness passed broken chips: {old!r}"


# ===== the Telegram layer: MainButton, theme, swipes (roadmap 8.44) =======

@pytest.mark.parametrize("scenario, expected", [
    ("detail_waiting_mainbutton",
     "ok: waiting session -> MainButton Answer in chat, hidden under the menu"),
    ("theme_changed", "ok: themeChanged -> data-scheme dark"),
])
def test_telegram_layer_scenarios(node_bin, tmp_path, scenario, expected):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, scenario)
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert expected in proc.stdout, proc.stdout


def test_mainbutton_carries_start_session_on_the_form(node_bin, tmp_path):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_form(node_bin, tmp_path, INDEX_HTML, "mb.html", scenario="mainbutton")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: MainButton Start session -> POST /api/sessions, swipes restored" \
        in proc.stdout, proc.stdout


def test_the_harness_detects_an_unguarded_mainbutton(node_bin, tmp_path):
    """Guard the guard: the default mock has no MainButton (an older
    Telegram client). Drop the feature check and ordinary scenarios,
    which never touch the new API, must fail."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    old = "    var mb = mainButton();\n    if (!mb) { return; }\n"
    assert SOURCE_INDEX_HTML.count(old) == 1
    broken = SOURCE_INDEX_HTML.replace(old, "    var mb = tg.MainButton;\n", 1)
    for scenario in ("stop_busy", "grid_render"):
        proc = _drive_smoke(node_bin, tmp_path, broken, scenario)
        assert proc.returncode != 0, f"{scenario} passed with an unguarded MainButton"


@pytest.mark.parametrize("old, new, scenario, form", [
    pytest.param("                 is_active: !document.getElementById(\"new-create\").disabled };",
                 "                 is_active: true };",
                 "mainbutton", True, id="mainbutton-mirrors-validity"),
    pytest.param("    } else if (!overlayCloser && currentView.type === \"detail\" && lastDetailData &&",
                 "    } else if (currentView.type === \"detail\" && lastDetailData &&",
                 "detail_waiting_mainbutton", False, id="mainbutton-hidden-under-overlay"),
    pytest.param("    var off = currentView.type === \"new\" || currentView.type === \"report\" || "
                 "!!overlayCloser;",
                 "    var off = false;",
                 "mainbutton", True, id="swipes-off-on-the-form"),
    pytest.param("    try { tg.onEvent(\"themeChanged\", applyScheme); } catch (e) { /* older client */ }",
                 "", "theme_changed", False, id="theme-event"),
])
def test_the_harness_detects_a_broken_telegram_layer(node_bin, tmp_path, old, new, scenario, form):
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    assert SOURCE_INDEX_HTML.count(old) == 1, f"mutation site not found once: {old!r}"
    broken = SOURCE_INDEX_HTML.replace(old, new, 1)
    if form:
        proc = _drive_form(node_bin, tmp_path, broken, "broken-tg.html", scenario=scenario)
    else:
        proc = _drive_smoke(node_bin, tmp_path, broken, scenario)
    assert proc.returncode != 0, f"harness passed a broken Telegram layer: {old!r}"


# ===== settings schema text shown plain (roadmap 8.44) =====================
#
# settings_schema() is shared with /settings in the chat: its titles lead
# with an emoji and its labels carry a " - " separator; the probe group
# below carries em dashes, as pass-through text can. Every surface that
# renders it (Settings tab, session settings, the new form) goes through
# renderOptionGroup, which must show it plain.

_PROBE_GROUP = {
    "section": "probe", "field": "probe_field", "title": "🧪 Probe — group",
    "options": [
        {"value": "a", "label": "On — a probe label", "help": "help — text"},
        {"value": "b", "label": "Off", "help": ""},
    ],
}


@pytest.fixture
def real_schema(tmp_path, monkeypatch):
    """The real settings_schema() plus a probe group that always carries an
    emoji title and em dashes, handed to the harness through the env."""
    from aipager.bot.settings_menu import settings_schema

    schema = settings_schema() + [_PROBE_GROUP]
    path = tmp_path / "schema.json"
    path.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("AIPAGER_TEST_SCHEMA", str(path))
    return schema


def test_settings_surfaces_show_schema_text_plain(node_bin, tmp_path, real_schema):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, "schema_plain")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: schema text -> no em dash, bare titles, header shows the lead" in proc.stdout


def test_the_new_form_shows_schema_text_plain(node_bin, tmp_path, real_schema):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_form(node_bin, tmp_path, INDEX_HTML, "schema.html", scenario="schema_plain")
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "ok: form schema text -> no em dash, bare titles, header shows the lead" \
        in proc.stdout, proc.stdout


_SCHEMA_PLAIN_MUTANTS = [
    pytest.param("    title.textContent = groupTitle(opts.title);",
                 "    title.textContent = opts.title;", id="title"),
    pytest.param("      : (currentOpt ? labelLead(currentOpt.label) : \"-\");",
                 "      : (currentOpt ? currentOpt.label : \"-\");", id="header-value"),
    pytest.param("        main.textContent = plain(o.label);",
                 "        main.textContent = o.label;", id="row-label"),
    pytest.param("          help.textContent = plain(o.help);",
                 "          help.textContent = o.help;", id="row-help"),
]


@pytest.mark.parametrize("old, new", _SCHEMA_PLAIN_MUTANTS)
def test_the_harness_detects_schema_text_shown_raw(node_bin, tmp_path, real_schema, old, new):
    """Guard the guard: drop any one normalisation and both the settings
    scenario and the new-form scenario must fail."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    assert SOURCE_INDEX_HTML.count(old) == 1, f"mutation site not found once: {old!r}"
    broken = SOURCE_INDEX_HTML.replace(old, new, 1)
    proc = _drive_smoke(node_bin, tmp_path, broken, "schema_plain")
    assert proc.returncode != 0, f"settings scenario passed with {old!r} broken"
    proc = _drive_form(node_bin, tmp_path, broken, "broken-schema.html", scenario="schema_plain")
    assert proc.returncode != 0, f"form scenario passed with {old!r} broken"


# ===== the chat switcher (roadmap 8.73) ====================================

@pytest.mark.parametrize("scenario, expected", [
    ("chats_one", "ok: one chat -> no switcher, every call names it"),
    ("chats_two", "ok: two chats -> switcher, switch polls and remembers, settings follow"),
    ("chats_saved", "ok: a saved chat -> the first poll is already for it"),
    ("chats_saved_stale", "ok: a stale saved chat -> the default chat"),
    ("chats_storage_throws", "ok: no storage -> the switcher still works"),
    ("chats_late", "ok: a late answer for the chat left behind is dropped"),
    ("chats_late_settings", "ok: late settings for the chat left behind are dropped"),
    ("chats_late_options", "ok: late new-session options for the chat left behind are dropped"),
    ("chats_late_updates", "ok: a late update status for the chat left behind is dropped"),
    ("chats_late_pref_write",
     "ok: a settings write answered after a switch leaves the new chat alone"),
    ("chats_late_check", "ok: an update check answered after a switch stays hidden"),
    ("chats_late_check_both",
     "ok: an update check answered after a switch leaves the new chat's block ready"),
    ("chats_late_pref_fail",
     "ok: a settings write refused after a switch leaves the new chat alone"),
])
def test_chat_switcher_scenarios(node_bin, tmp_path, scenario, expected):
    """Someone in two chats sees a switcher and every request names the
    chosen chat; someone in one chat sees nothing new."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, scenario)
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert expected in proc.stdout, proc.stdout


# ===== the problem report page (roadmap 8.112 follow-up) ===================
#
# tests/js/miniapp_report.js opens the page from Settings with a stubbed
# server and drives it: what it shows, what it posts, and how the
# Telegram chrome follows.

REPORT_HARNESS = Path(__file__).parent / "js" / "miniapp_report.js"


def _drive_report(node_bin, tmp_path, html, scenario, env=None):
    import os
    page = tmp_path / f"report-{scenario}.html"
    page.write_text(html, encoding="utf-8")
    return subprocess.run(
        [node_bin, str(REPORT_HARNESS), str(page), scenario],
        capture_output=True, text=True, timeout=60,
        env=dict(os.environ, **(env or {})),
    )


def _report_ok(node_bin, tmp_path, scenario, expect, html=None, env=None):
    from aipager.miniapp.static import INDEX_HTML
    proc = _drive_report(node_bin, tmp_path, html or INDEX_HTML, scenario, env)
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert expect in proc.stdout, proc.stdout


def test_report_page_opens_with_backbutton_and_summary(node_bin, tmp_path):
    _report_ok(node_bin, tmp_path, "ready", "ok: report page opens")


def test_report_send_posts_only_draft_and_note(node_bin, tmp_path):
    _report_ok(node_bin, tmp_path, "send_ok", "ok: send posts {draft, note}")


def test_report_mainbutton_mirrors_send(node_bin, tmp_path):
    """Send report while the form can send, inactive while loading or
    with an over-long note, Done on a result, Try again after a failed
    build (driven through ready, emoji_count, send_ok and build_failed)."""
    for scenario in ("ready", "emoji_count", "send_ok", "build_failed"):
        _report_ok(node_bin, tmp_path, scenario, "ok:")


def test_report_note_changed_is_shown_back(node_bin, tmp_path):
    _report_ok(node_bin, tmp_path, "note_changed", "ok: a tidied note")


def test_report_stale_draft_loads_a_fresh_one(node_bin, tmp_path):
    _report_ok(node_bin, tmp_path, "stale", "ok: a stale draft")


def test_report_try_later_keeps_the_page(node_bin, tmp_path):
    _report_ok(node_bin, tmp_path, "try_later", "ok: try later")


def test_report_too_old_shows_the_command_as_code(node_bin, tmp_path):
    _report_ok(node_bin, tmp_path, "too_old", "ok: too old")


def test_report_page_escapes_report_values(node_bin, tmp_path):
    _report_ok(node_bin, tmp_path, "escape", "ok: report values and the note never reach markup")


def test_report_back_while_sending_stays(node_bin, tmp_path):
    _report_ok(node_bin, tmp_path, "back_while_sending", "ok: Back while sending stays")


def test_report_back_sends_nothing(node_bin, tmp_path):
    _report_ok(node_bin, tmp_path, "back_cancels", "ok: Back sends nothing")


def test_report_counter_counts_code_points(node_bin, tmp_path):
    _report_ok(node_bin, tmp_path, "emoji_count", "ok: the counter counts code points")


def test_report_forbidden_shows_owner_only_and_app_lives(node_bin, tmp_path):
    _report_ok(node_bin, tmp_path, "forbidden", "ok: 403 shows Owner only")


def test_report_group_scope_points_to_the_private_chat(node_bin, tmp_path):
    _report_ok(node_bin, tmp_path, "group", "ok: a group chat")


def test_report_build_failure_offers_try_again(node_bin, tmp_path):
    _report_ok(node_bin, tmp_path, "build_failed", "ok: a failed build")


@pytest.mark.parametrize("scenario, expect", [
    ("still_sending", "ok: still sending is shown in view"),
    ("too_many", "ok: too many taps is shown in view"),
    ("no_answer", "ok: no answer is shown in view"),
])
def test_report_send_status_is_seen_and_felt(node_bin, tmp_path, scenario, expect):
    """Send is often tapped from the bottom of the page and the status line
    sits under the note: 409, 429 and no answer scroll it into view and
    buzz (note_changed, stale and try_later assert the same)."""
    _report_ok(node_bin, tmp_path, scenario, expect)


def test_report_answer_without_a_line_never_reads_undefined(node_bin, tmp_path):
    _report_ok(node_bin, tmp_path, "no_line", "ok: an answer without a line")


def test_report_other_status_reads_try_later_not_no_answer(node_bin, tmp_path):
    _report_ok(node_bin, tmp_path, "other_status", "ok: another status shows the try-later")


def test_report_page_try_later_is_the_shared_wording():
    """The page's own copy of the try-later line (used when an answer has
    no line, or an unexpected status) is wording.TRY_LATER, byte for byte.
    The page holds keys since multilingual phase 4: the line lives in the
    page catalog (ui_text.REPORT_TRY_LATER), which the page names."""
    from aipager.miniapp import ui_text
    from aipager.miniapp.static import index_html
    from aipager.report import wording

    assert str(ui_text.REPORT_TRY_LATER) == wording.TRY_LATER
    page = index_html(sdk_from_self=True)
    assert f'var RP_TRY = "{ui_text.REPORT_TRY_LATER.key}";' in page
    assert json.dumps({ui_text.REPORT_TRY_LATER.key: wording.TRY_LATER},
                      separators=(",", ":"))[1:-1] in page


def test_report_exact_block_matches_preview(node_bin, tmp_path, monkeypatch):
    """The page's live exact block is the very text the server sends for
    that note: Python's json.dumps(indent=2, ensure_ascii=False) of the
    draft with the note last, on a note with quotes, a backslash, a
    newline, a ZWJ emoji, a subdivision flag and a direction mark."""
    import copy

    from aipager.report import builder, send
    from aipager.report import schema as sc
    from tests.report_ui_harness import pin_version

    pin_version(monkeypatch)
    report = builder.build_report("manual", errors=[], counters={"stale_busy": 2},
                                  log_digest=[], context=builder.ReportContext())
    note = 'It said "no" \\ then\nfroze 👩‍💻 🏴󠁧󠁢󠁷󠁬󠁳󠁿 a\u200eb'
    assert sc.normalize_note(note) == note
    candidate = copy.deepcopy(report)
    candidate["note"] = note
    expected = send.checked_preview(candidate)
    assert expected is not None
    fixture = tmp_path / "report.json"
    fixture.write_text(json.dumps({"report": report, "areas": [], "note": note,
                                   "expected": expected.decode("utf-8")}), encoding="utf-8")
    _report_ok(node_bin, tmp_path, "exact", "ok: the exact block equals the bytes sent",
               env={"AIPAGER_TEST_REPORT": str(fixture)})


def test_the_report_harness_detects_a_broken_page(node_bin, tmp_path):
    """Guard the guard: an rpSend that does nothing must fail send_ok."""
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    old = "  function rpSend() {\n    if (!rpCanSend()) { return; }\n"
    assert SOURCE_INDEX_HTML.count(old) == 1
    broken = SOURCE_INDEX_HTML.replace(old, "  function rpSend() {\n    return;\n", 1)
    proc = _drive_report(node_bin, tmp_path, broken, "send_ok")
    assert proc.returncode != 0, "harness passed a page whose Send does nothing"


# ----- the Usage page (roadmap 8.131) -------------------------------------------

@pytest.mark.parametrize("scenario, expected", [
    ("usage_open", "ok: usage tab -> bars, tables, no Back, Sessions and back again"),
    ("usage_first_paint",
     "ok: the Usage tab is there from the first paint, whatever the grid says"),
    ("usage_refused", "ok: usage 403 -> the tab stays with the owner-and-admins line, no notice"),
    ("usage_expired", "ok: usage 401 -> the app's expired state, no Try again"),
    ("usage_failed", "ok: usage_failed -> the line and Try again, which shows the numbers"),
    ("usage_offline", "ok: usage_offline -> the line and Try again, which shows the numbers"),
    ("usage_timeout", "ok: usage_timeout -> the line and Try again, which shows the numbers"),
    ("usage_body_stall",
     "ok: usage_body_stall -> the line and Try again, which shows the numbers"),
    ("chats_usage", "ok: usage tab + chat switch -> each chat's own answer, never the other's"),
    ("chats_usage_late", "ok: a late answer for the old chat never shows its numbers"),
    ("chats_usage_late_refusal", "ok: a late refusal for the old chat never shows its line"),
    ("chats_usage_settings", "ok: settings tab + chat switch -> the Usage tab stays in the bar"),
    ("usage_no_tokens", "ok: no tokens -> no chart"),
    ("usage_check_notes",
     "ok: a failed check's notes show under the sign-in and for the plan"),
    ("usage_near_flag", "ok: the server's near flag decides the amber bar"),
    ("usage_chart_fits", "ok: chart labels usage_chart_fits"),
    ("usage_chart_today", "ok: chart labels usage_chart_today"),
    ("usage_chart_narrow", "ok: chart labels usage_chart_narrow"),
    ("usage_chart_resize", "ok: chart labels follow a resize"),
    ("chats_usage_settings_race",
     "ok: usage tab -> switch -> settings -> a late answer is dropped"),
])
def test_usage_page_scenarios(node_bin, tmp_path, scenario, expected):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, scenario)
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert expected in proc.stdout, proc.stdout


_USAGE_MUTANTS = [
    pytest.param(
        '<button type="button" class="tabbar-btn" id="maintab-usage">',
        '<button type="button" class="tabbar-btn" id="maintab-usage" hidden>',
        "usage_first_paint", id="the-tab-is-in-the-first-paint"),
    pytest.param(
        '<button type="button" class="tabbar-btn" id="maintab-usage">',
        '<button type="button" class="tabbar-btn" id="maintab-usage" hidden>',
        "usage_refused", id="a-member-has-the-tab"),
    pytest.param(
        '          usageMessage("ui.usage.admins_only", false);',
        '          usageMessage("ui.usage.load_failed", true);',
        "usage_refused", id="403-says-owner-and-admins"),
    pytest.param(
        '          usageMessage("ui.usage.admins_only", false);',
        '          setMainTab("sessions");',
        "usage_refused", id="403-stays-on-the-tab"),
    pytest.param(
        '          usageMessage("ui.usage.admins_only", false);',
        '          usageMessage("ui.usage.admins_only", false); showNotice(t("ui.action.failed"), "err");',
        "usage_refused", id="403-pops-no-notice"),
    pytest.param(
        '          usageMessage("ui.usage.load_failed", true);   // away, 5xx, bad body',
        '          usageMessage("ui.usage.load_failed", false);',
        "usage_failed", id="a-failure-offers-try-again"),
    pytest.param(
        '          usageMessage("ui.usage.load_failed", true);   // away, 5xx, bad body',
        '          usageMessage("ui.usage.admins_only", true);',
        "usage_offline", id="a-dropped-network-says-not-loaded"),
    pytest.param(
        '      btn.addEventListener("click", function () { openUsage(); });',
        "",
        "usage_failed", id="try-again-asks-again"),
    pytest.param(
        '        reject(new Error("timeout"));\n      }, USAGE_TIMEOUT_MS);',
        '      }, USAGE_TIMEOUT_MS);',
        "usage_timeout", id="no-answer-ends-as-a-failure"),
    pytest.param(
        "        return res.json();\n      }).then(function (d) { clearTimeout(timer); resolve(d); },",
        "        clearTimeout(timer);\n        return res.json();\n"
        "      }).then(function (d) { clearTimeout(timer); resolve(d); },",
        "usage_body_stall", id="a-stalled-body-ends-as-a-failure"),
    pytest.param(
        "        if (stale()) { return; }\n        if ((d && d.ui)",
        "        if ((d && d.ui)",
        "chats_usage_late", id="a-late-answer-for-the-old-chat-is-dropped"),
    pytest.param(
        '    var stale = function () { return seq !== usageSeq || currentView.type !== "usage"; };',
        "    var stale = function () { return seq !== usageSeq; };",
        "chats_usage_settings_race", id="a-late-answer-off-the-tab-is-dropped"),
    pytest.param(
        "        if (stale()) { return; }\n        if (err && err.authFailed)",
        "        if (err && err.authFailed)",
        "chats_usage_late_refusal", id="a-late-refusal-for-the-old-chat-is-dropped"),
    pytest.param(
        "    host.innerHTML = \"\";\n    usageText(host, \"sect-note\", t(\"ui.shell.loading\"));",
        "    usageText(host, \"sect-note\", t(\"ui.shell.loading\"));",
        "chats_usage", id="a-switch-clears-the-old-chats-numbers"),
    pytest.param(
        '    usage:    { section: "view-usage",    topLevel: true,  polls: null }',
        '    usage:    { section: "view-usage",    topLevel: false, polls: null }',
        "usage_open", id="usage-tab-is-top-level"),
    pytest.param(
        '      openUsage();          // the new chat\'s numbers, or its own line',
        '      showView("grid"); pollTick();',
        "chats_usage", id="chat-switch-rechecks-usage"),
    pytest.param(
        '    if (mainTab === "usage") { openUsage(); return; }\n',
        "",
        "usage_open", id="showgrid-keeps-the-usage-tab"),
    pytest.param(
        '            var fill = make("div", w.near ? "ubar-fill is-near" : "ubar-fill");',
        '            var fill = make("div", "ubar-fill");',
        "usage_open", id="near-the-limit-is-amber"),
    pytest.param(
        "      var h = max > 0 ? Math.round(v / max * CHART_PX) : 0;",
        "      var h = max > 0 ? Math.round(v / (max + 1000) * CHART_PX) : 0;",
        "usage_open", id="the-tallest-day-sets-the-scale"),
    pytest.param(
        "    days.forEach(function (c) { max = Math.max(max, Number(c.value) || 0); });",
        "    days.forEach(function (c) { max = Math.max(max, 1500); });",
        "usage_open", id="the-scale-is-the-max-not-today"),
    pytest.param(
        '      var col = make("div", c.today ? "uchart-col is-today" : "uchart-col");',
        '      var col = make("div", "uchart-col");',
        "usage_open", id="today-is-highlighted"),
    pytest.param(
        '      setAttr(bar, "style", "height:" + (v > 0 ? Math.max(3, h) : 2) + "px");',
        '      setAttr(bar, "style", "height:" + h + "px");',
        "usage_open", id="a-zero-day-is-a-stub"),
    pytest.param(
        "      usageChart(host, tok, (d.ui && d.ui.code) || L.code);\n",
        "",
        "usage_open", id="the-chart-renders"),
    pytest.param(
        "      if (m[2] && over(m[0])) { put(m[0], m[2]); names.push(m); }",
        "",
        "usage_chart_today", id="today-gives-way-to-its-weekday"),
    pytest.param(
        "      names.forEach(function (m) { put(m[0], weekdayName(m[3], code, \"narrow\")); });",
        "",
        "usage_chart_narrow", id="too-long-weekdays-go-narrow"),
    pytest.param(
        "      return !!word && word.offsetWidth > el.clientWidth - 4;",
        "      return false;",
        "usage_chart_today", id="labels-are-measured"),
    pytest.param(
        "      return !!word && word.offsetWidth > el.clientWidth - 4;",
        "      return true;",
        "usage_chart_fits", id="a-fitting-label-stays"),
    pytest.param(
        "      if (chartFit && currentView.type === \"usage\") { chartFit(); }",
        "",
        "usage_chart_resize", id="a-resize-fits-the-labels-again"),
    pytest.param(
        "    marks.forEach(function (m) { put(m[0], m[1]); });\n",
        "",
        "usage_chart_resize", id="a-refit-starts-from-the-first-texts"),
    pytest.param(
        '          if (w.state !== "reset") {',
        "          if (true) {",
        "usage_open", id="no-bar-for-a-reset-window"),
    pytest.param(
        "var pct = Math.max(0, Math.min(100, Number(w.pct) || 0));",
        "var pct = Math.max(0, Number(w.pct) || 0);",
        "usage_open", id="bar-capped"),
    pytest.param(
        "        if (res.status === 401) {",
        "        if (res.status === 401 || res.status === 403) {",
        "usage_refused", id="403-does-not-expire"),
    pytest.param(
        "        if (err && err.authFailed) { handleFetchError(err); return; }\n"
        "        if (err && err.httpStatus === 403) {",
        "        if (err && err.httpStatus === 403) {",
        "usage_expired", id="401-expires-the-app"),
]


_USAGE_MUTANTS += [
    pytest.param(
        '        usageText(card, "usage-sub", login.note);\n',
        "",
        "usage_check_notes", id="a-sign-ins-check-note-is-drawn"),
    pytest.param(
        '      usageText(host, "sect-note", plan.note);\n',
        "",
        "usage_check_notes", id="a-plan-check-note-is-drawn"),
]


@pytest.mark.parametrize("old, new, scenario", _USAGE_MUTANTS)
def test_the_usage_harness_detects_a_broken_page(node_bin, tmp_path, old, new, scenario):
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    assert SOURCE_INDEX_HTML.count(old) == 1, f"mutation site not found once: {old!r}"
    broken = SOURCE_INDEX_HTML.replace(old, new, 1)
    proc = _drive_smoke(node_bin, tmp_path, broken, scenario)
    assert proc.returncode != 0, (
        f"harness passed a page with {old!r} broken\nstdout: {proc.stdout}"
    )


# ===== Settings -> New sessions: effort dropdown + running-sessions dialog ==
# The operator asked for a confirmation dialog and for Effort to be the same
# dropdown as Model (2026-11-29): an in-page card and a segmented control
# shipped instead.

_NS_SCENARIOS = {
    "ns_effort_dropdown": "ok: effort -> the Model dropdown, Default then low..max",
    "ns_effort_also": "ok: effort high -> dialog -> Also -> apply (no re-read) -> "
                      "Back held -> report -> Close",
    "ns_model_warn": "ok: model Opus -> dialog -> Also -> warning -> Switch -> apply "
                     "(confirm_reread)",
    "ns_back_question": "ok: back on the question -> closed, nothing switched",
    "ns_backdrop_question": "ok: backdrop on the question -> closed, nothing switched",
    "ns_cancel_question": "ok: cancel on the question -> closed, nothing switched",
    "ns_back_warning": "ok: back on the warning -> closed, nothing switched",
    "ns_cancel_warning": "ok: cancel on the warning -> closed, nothing switched",
    "ns_save_then_leave": "ok: save -> leave Settings -> no dialog",
    "ns_apply_slow": "ok: slow switch -> Close -> closed, the late report stays out",
    "ns_apply_fails": "ok: failed switch -> dialog closed",
    "ns_new_form_shown_level": "ok: new form -> tap the shown Default -> the chat's effort "
                               "high still applies",
}


@pytest.mark.parametrize("scenario", sorted(_NS_SCENARIOS))
def test_new_sessions_dropdown_and_dialog(node_bin, tmp_path, scenario):
    """Effort is the Model dropdown (Default, then low..max); after a save
    with sessions running, the question opens in the confirm dialog; for
    the model, "Also" goes through the red warning before the apply carries
    confirm_reread; the switch in flight ignores Back, Escape and the
    backdrop (a Close comes back only when it takes unusually long); the
    report shows in the dialog; Back, the backdrop or Cancel on the question
    or the warning switches nothing, and a redraw never brings it back."""
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_controls(node_bin, tmp_path, INDEX_HTML, scenario)
    assert proc.returncode == 0, (
        f"{scenario} failed:\nstdout: {proc.stdout}\nstderr: {proc.stderr}")
    assert _NS_SCENARIOS[scenario] in proc.stdout, proc.stdout


# ===== the session page: changed where it is shown (option A) ==============
#
# The name renames in place (its pencil), the Settings card holds Model (a
# sheet with the cost warning), Effort (six stops) and Permissions (Ask |
# Auto | Full access, a confirm sheet for a switch that restarts), Info the
# facts that cannot change there, and ⋮ only actions. Each scenario below
# has a mutant in _SETTINGS_MUTANTS that breaks the guard it names.

_SETTINGS_SCENARIOS = [
    ("mode_full_confirms",
     "ok: mode full access -> confirm sheet -> one POST /api/sessions/dev/perms"),
    ("mode_busy_wording", "ok: mode busy -> Stop task & switch wording -> POST perms"),
    ("mode_tasks_wording", "ok: mode tasks -> Stop task & switch wording -> POST perms"),
    ("mode_full_needs_admin",
     "ok: mode full access needs admin -> disabled with reason, nothing sent"),
    ("mode_in_place", "ok: mode ask -> auto in place -> one POST, no confirm, sent toast"),
    ("mode_leave_full", "ok: mode leave full access -> confirm -> POST mode ask"),
    ("mode_restart_flag_confirms", "ok: mode restarts flag -> Ask to Auto asks first"),
    ("rename_inline_valid", "ok: rename inline -> Enter -> one POST /api/sessions/dev/rename"),
    ("rename_inline_cancel",
     "ok: rename inline -> Escape and Cancel restore the name, nothing sent"),
    ("rename_inline_back", "ok: rename inline -> Back cancels the edit and stays on the page"),
    ("rename_inline_poll", "ok: rename inline -> a poll keeps the typed text"),
    ("rename_inline_invalid",
     "ok: rename inline invalid -> Save disabled with the reason, nothing sent"),
    ("rename_inline_conflict",
     "ok: rename inline conflict -> the field stays with the server's reason"),
    ("model_sheet_pick",
     "ok: model sheet -> POST /api/sessions/dev/model -> switching… -> Opus 5.5"),
    ("model_unconfirmed", "-> not confirmed (check the session)"),
    ("model_busy", "ok: model row inert while busy, with the reason"),
    ("model_sheet_closes_on_change", "ok: a changed session closes the model sheet and says so"),
    ("model_sheet_escape_returns_focus",
     "ok: Escape, Back and the backdrop close the sheet, focus back on the row"),
    ("effort_stop_pick", "ok: session effort -> stop high -> POST /api/sessions/dev/effort"),
    ("effort_same_level_noop", "ok: session effort -> the level in force sends nothing"),
    ("settings_read_only",
     "ok: read-only viewer -> plain values, nothing tappable, the read-only note"),
    ("settings_not_live", "ok: not live -> the Settings card is off with the server's reason"),
    ("detail_no_duplicate_model",
     "ok: Info -> context (meter), cost, folder; the model once, in Settings"),
    ("detail_header_lamp_plain", "ok: header lamp -> the state only, no context number"),
    ("menu_idle_actions", "ok: idle menu -> compact, clear, kill, restart"),
    ("menu_never_rename_or_modes", "ok: no status puts rename or a mode in the menu"),
    ("rename_back_closes_layer_first",
     "ok: rename inline -> Back closes the sheet or menu on top first"),
    ("effort_focus_survives_poll",
     "ok: effort -> a poll's rebuild keeps the focus on the same stop"),
    ("effort_rtl_arrows",
     "ok: effort -> arrow keys follow the page's direction (rtl reversed)"),
    ("effort_pick_keeps_focus",
     "ok: effort -> after a pick the focus is back on the picked stop"),
    ("mode_pick_keeps_focus",
     "ok: mode -> after a switch the focus is back on the picked segment"),
    ("model_pick_keeps_focus", "ok: model -> after a pick the focus is back on the Model row"),
    ("focus_restore_never_scrolls",
     "ok: the focus given back after a pick never scrolls the page"),
    ("status_lock_never_refocuses",
     "ok: a lock from a poll holds no focus, so idle again takes none back"),
    ("focus_moved_on_stays", "ok: the focus moved on during a pick stays where it went"),
    ("focus_hold_reset_other_session",
     "ok: opening another session drops the focus held for the last one"),
    ("effort_settled_while_busy_holds_no_focus",
     "ok: effort -> a pick settled while busy holds no focus for the turn end"),
    ("mode_settled_while_busy_holds_no_focus",
     "ok: mode -> a switch settled while busy holds no focus for the turn end"),
    ("effort_hold_spent_after_restore",
     "ok: effort -> a hold is spent once the focus is given back"),
    ("model_hold_spent_after_restore",
     "ok: model -> a hold is spent once the focus is given back"),
    ("model_hold_survives_poll_during_pick",
     "ok: model -> a poll during the pick keeps the row's focus for its end"),
    ("session_settings_heading_only_over_groups",
     "ok: Session settings heading shows only over its groups"),
]


@pytest.mark.parametrize("scenario, expected", _SETTINGS_SCENARIOS,
                         ids=[s for s, _ in _SETTINGS_SCENARIOS])
def test_session_page_settings_scenarios(node_bin, tmp_path, scenario, expected):
    from aipager.miniapp.static import INDEX_HTML

    proc = _drive_smoke(node_bin, tmp_path, INDEX_HTML, scenario)
    assert proc.returncode == 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert expected in proc.stdout, proc.stdout


_SETTINGS_MUTANTS = [
    # ⋮ holds actions only.
    pytest.param("    MENU_KEYS.forEach(function (key) {",
                 "    ACTION_ORDER.forEach(function (key) {",
                 ["menu_idle_actions", "bg_menu"], id="menu-from-menu-keys"),
    pytest.param('    return k !== "rename" && k !== "perms";',
                 '    return k !== "rename";',
                 ["menu_never_rename_or_modes"], id="menu-without-perms"),
    # No value twice; the header lamp has no number.
    pytest.param("      return !!INFO_FACTS[f.id];", "      return true;",
                 ["detail_no_duplicate_model"], id="info-filter"),
    pytest.param('    setHtml(ring, "");',
                 '    setHtml(ring, \'<span class="lamp-num">\' + status + "</span>");',
                 ["detail_header_lamp_plain"], id="lamp-plain"),
    # Read-only and not live.
    pytest.param("    var plainView = data.can_act === false;", "    var plainView = false;",
                 ["settings_read_only"], id="read-only-is-plain"),
    pytest.param('    return data.controls_reason ? "off" : "on";', '    return "on";',
                 ["settings_not_live"], id="not-live-is-off"),
    # Permissions.
    pytest.param("    if (m.restarts) {", '    if (m.id === "full") {',
                 ["mode_restart_flag_confirms"], id="confirm-by-restarts"),
    pytest.param("    if (m.restarts) {", "    if (true) {",
                 ["mode_in_place"], id="in-place-no-confirm"),
    pytest.param("    if (m.restarts) {", "    if (false) {",
                 ["mode_full_confirms", "mode_leave_full"], id="full-confirms"),
    pytest.param("    var busy = isWorking(data.status);",
                 '    var busy = data.status === "busy";',
                 ["mode_tasks_wording"], id="tasks-wording"),
    pytest.param('    setNote("detail-mode-note", reasons.join(" "));', "",
                 ["mode_full_needs_admin"], id="disabled-mode-reason"),
    pytest.param("      btn.disabled = !usable;", "      btn.disabled = false;",
                 ["mode_full_needs_admin"], id="disabled-mode-inert"),
    pytest.param("    modeSwitch = { label: label };", "",
                 ["mode_in_place"], id="mode-locks-while-sending"),
    # Model.
    pytest.param('    box.appendChild(warningCallout(["ui.model.warn_body", '
                 '"ui.model.warn_cheaper"]));', "",
                 ["model_sheet_pick"], id="sheet-warning"),
    pytest.param('var MODEL_SWITCHING_TEXT = "ui.model.switching";',
                 'var MODEL_SWITCHING_TEXT = "";',
                 ["model_sheet_pick"], id="model-switching-text"),
    pytest.param("    if (overlayCloser && overlayGuard && overlayGuard.fn(data) !== "
                 "overlayGuard.sig) {", "    if (false) {",
                 ["model_sheet_closes_on_change"], id="sheet-closes-on-change"),
    pytest.param("    var back = overlayReturn || kebab;", "    var back = kebab;",
                 ["model_sheet_escape_returns_focus"], id="focus-returns"),
    # Effort.
    pytest.param('    if (level === (data.effort || "")) { return; }', "",
                 ["effort_same_level_noop"], id="effort-same-level"),
    pytest.param("    var on = view === \"on\" && !!state && !!state.available && !sw;",
                 "    var on = view === \"on\" && !!state && !!state.available;",
                 ["effort_stop_pick"], id="effort-locks-while-sending"),
    # Rename in place.
    pytest.param('    if (e.key === "Escape") {', "    if (false) {",
                 ["rename_inline_cancel"], id="rename-escape"),
    pytest.param('      if (renameEdit && currentView.type === "detail") '
                 '{ cancelRenameInline(); return; }', "",
                 ["rename_inline_back"], id="rename-back"),
    pytest.param("    setText(document.getElementById(\"detail-label\"), d.label || \"\");",
                 "    setText(document.getElementById(\"detail-label\"), d.label || \"\");\n"
                 "    document.getElementById(\"detail-rename-input\").value = d.label;",
                 ["rename_inline_poll"], id="rename-poll"),
    pytest.param("  function renameValidationError(value) {\n",
                 "  function renameValidationError(value) {\n    return \"\";\n",
                 ["rename_inline_invalid"], id="rename-validation"),
    pytest.param('    if (!renameEdit || document.getElementById("detail-rename-save").disabled) '
                 '{ return; }', "    if (!renameEdit) { return; }",
                 ["rename_inline_invalid"], id="rename-disabled-save"),
    pytest.param('      if (!edit) { showNotice(why, "err"); return; }',
                 '      cancelRenameInline(true);\n      if (!edit) { showNotice(why, "err"); return; }',
                 ["rename_inline_conflict"], id="rename-conflict-keeps-field"),
    pytest.param("    input.value = data.label;", '    input.value = "";',
                 ["rename_inline_valid"], id="rename-prefill"),
    # Back closes the layer on top before it cancels a rename.
    pytest.param("      if (overlayCloser) { overlayCloser(); return; }\n"
                 '      if (renameEdit && currentView.type === "detail") '
                 "{ cancelRenameInline(); return; }\n",
                 '      if (renameEdit && currentView.type === "detail") '
                 "{ cancelRenameInline(); return; }\n"
                 "      if (overlayCloser) { overlayCloser(); return; }\n",
                 ["rename_back_closes_layer_first"], id="back-closes-layer-first"),
    # The keyboard focus: kept across a rebuild, given back after a pick,
    # arrows follow the page's direction.
    pytest.param("    focusQuietly(target);\n", "",
                 ["effort_focus_survives_poll"], id="refocus-after-rebuild"),
    pytest.param("heldFocus = own ? { host: host, value: value } : null;", "heldFocus = null;",
                 ["effort_pick_keeps_focus", "mode_pick_keeps_focus"], id="focus-held-while-locked"),
    pytest.param("      modelFocusHeld = own && (hadFocus || modelFocusHeld);",
                 "      modelFocusHeld = false;",
                 ["model_pick_keeps_focus"], id="model-focus-held"),
    # The focus given back never scrolls the page, is held only for this
    # page's own request, never taken from where the operator moved it,
    # and never carried to another session's page.
    pytest.param("    try { el.focus({ preventScroll: true }); }", "    try { el.focus(); }",
                 ["focus_restore_never_scrolls"], id="focus-prevent-scroll"),
    pytest.param("heldFocus = own ? { host: host, value: value } : null;",
                 "heldFocus = { host: host, value: value };",
                 ["status_lock_never_refocuses"], id="hold-only-own-request"),
    pytest.param('    refocus(host, "data-level", had, !!sw);',
                 '    refocus(host, "data-level", had, true);',
                 ["status_lock_never_refocuses"], id="effort-own-request"),
    pytest.param('    refocus(host, "data-mode", had, sending);',
                 '    refocus(host, "data-mode", had, true);',
                 ["status_lock_never_refocuses"], id="mode-own-request"),
    pytest.param("      modelFocusHeld = own && (hadFocus || modelFocusHeld);",
                 "      modelFocusHeld = hadFocus || modelFocusHeld;",
                 ["status_lock_never_refocuses"], id="model-hold-only-own-request"),
    pytest.param('    if (detailChanged("settings-mode", gate.concat([data.modes,',
                 '    if (detailChanged("settings-mode", gate.concat([data.status, data.modes,',
                 ["status_lock_never_refocuses"], id="mode-not-rebuilt-on-status"),
    pytest.param("      if (!focusLost()) { heldFocus = null; return; }\n", "",
                 ["focus_moved_on_stays"], id="refocus-unless-moved-on"),
    pytest.param("      if (focusLost()) { focusQuietly(row); }",
                 "      focusQuietly(row);",
                 ["focus_moved_on_stays"], id="model-refocus-unless-moved-on"),
    pytest.param("    heldFocus = null;\n    modelFocusHeld = false;\n", "    modelFocusHeld = false;\n",
                 ["focus_hold_reset_other_session"], id="open-detail-drops-held-focus"),
    pytest.param("    heldFocus = null;\n    modelFocusHeld = false;\n", "    heldFocus = null;\n",
                 ["focus_hold_reset_other_session"], id="open-detail-drops-model-hold"),
    # A hold ends: a pick that settles while a poll has the session busy
    # drops it, a hold given back is spent, and a poll during the page's
    # own model pick keeps it.
    pytest.param("heldFocus = own ? { host: host, value: value } : null;",
                 "heldFocus = own ? { host: host, value: value } : heldFocus;",
                 ["effort_settled_while_busy_holds_no_focus",
                  "mode_settled_while_busy_holds_no_focus"], id="settle-while-busy-drops-hold"),
    pytest.param("    if (held) { heldFocus = null; }\n", "",
                 ["effort_hold_spent_after_restore"], id="hold-spent-after-restore"),
    pytest.param("    } else if (modelFocusHeld) {\n      modelFocusHeld = false;\n",
                 "    } else if (modelFocusHeld) {\n",
                 ["model_hold_spent_after_restore"], id="model-hold-spent-after-restore"),
    pytest.param("      modelFocusHeld = own && (hadFocus || modelFocusHeld);",
                 "      modelFocusHeld = own && hadFocus;",
                 ["model_hold_survives_poll_during_pick"], id="model-hold-survives-poll"),
    # "Session settings" never heads Changed files and Timeline alone.
    pytest.param("    title.hidden = !hasGroups;", "    title.hidden = false;",
                 ["session_settings_heading_only_over_groups"], id="heading-only-over-groups"),
    pytest.param("    title.hidden = !hasGroups;", "    title.hidden = true;",
                 ["session_settings_heading_only_over_groups"], id="heading-over-groups"),
    pytest.param("    title.hidden = true;\n    readOnly.hidden = true;\n", "",
                 ["session_settings_heading_only_over_groups"], id="heading-hidden-while-loading"),
    pytest.param("    title.hidden = true;\n    readOnly.hidden = true;\n", "    title.hidden = true;\n",
                 ["session_settings_heading_only_over_groups"],
                 id="read-only-note-hidden-while-loading"),
    pytest.param("    readOnly.hidden = canEdit || !hasGroups;", "    readOnly.hidden = canEdit;",
                 ["session_settings_heading_only_over_groups"], id="read-only-note-only-over-groups"),
    pytest.param('    if (document.documentElement.getAttribute("dir") === "rtl" &&',
                 "    if (false &&", ["effort_rtl_arrows"], id="rtl-arrows"),
    # The background job's question still asks in the app from a segment.
    pytest.param('      if (r.status === 409 && r.data && r.data.error === "bg_busy" && '
                 "r.data.can_force &&", "      if (false &&",
                 ["bg_perms_busy_asks"], id="bg-perms-asks"),
]


@pytest.mark.parametrize("old, new, scenarios", _SETTINGS_MUTANTS)
def test_the_settings_harness_detects_a_broken_guard(node_bin, tmp_path, old, new, scenarios):
    from aipager.miniapp.static import SOURCE_INDEX_HTML

    assert SOURCE_INDEX_HTML.count(old) == 1, f"mutation site not found once: {old!r}"
    broken = SOURCE_INDEX_HTML.replace(old, new, 1)
    for scenario in scenarios:
        proc = _drive_smoke(node_bin, tmp_path, broken, scenario)
        assert proc.returncode != 0, (
            f"{scenario} passed a page with {old!r} broken\nstdout: {proc.stdout}"
        )
