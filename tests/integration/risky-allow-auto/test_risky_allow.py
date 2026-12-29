"""Allow on Claude Code's risky-removal question in Auto (roadmap 8.156).

Claude Code does not take the hook's allow there: its own dialog comes up
and must be answered, only while it is that very dialog, and aipager says
"Allowed" only once Claude Code took it. Every guard has a test here that
fails without it."""

from __future__ import annotations

import pytest

from aipager.bot import risky_allow
from tests.rm_clock_bb import RM, restart
from tests.two_prompts_rig import BG, CARD, answers

SENDING = "Passing your Allow to Claude Code…"
OPEN = "Claude Code didn't take your Allow"
GONE = "Claude Code no longer shows this question"
UNSEEN = "aipager can't see whether Claude Code took your Allow"
ORDER = "aipager can't tell which prompt Claude Code is showing first"


def ask(env, **kw):
    kw.setdefault("mode", "auto")
    kw.setdefault("suggestions", None)  # as 2.1.358 sends it in Auto
    env.rm(**kw)


def lines(env):
    return [m["text"] for m in env.rig.sent if m.get("reply_markup") is None]


def allowed(env):
    return [a for a in env.audit() if a["action"] == "Allowed"]


def answer_lines(env):
    return [t for t in lines(env) if "Allowed" in t]


def ran(env, command=RM, tuid="toolu_p1", failed=False):
    env.hook("PostToolUseFailure" if failed else "PostToolUse", tool_name="Bash",
             tool_input={"command": command, "description": command}, tool_use_id=tuid,
             **({"error": "exit 1"} if failed else {}))


# -- the way it goes with Claude Code 2.1.358 -------------------------------------

@pytest.mark.parametrize("which", ["env", "senv"])
def test_the_dialog_that_follows_the_hooks_answer_gets_one_enter(which, request):
    env = request.getfixturevalue(which)
    env.claude.ignores_the_hook()
    ask(env)
    q = env.rig.tap(env.surface(), "allow")
    assert [d["behavior"] for _r, d in env.rig.decisions] == ["allow"]
    assert len(env.claude.enters) == 1
    assert answers(q)[0] == SENDING
    assert len(allowed(env)) == 1 and len(answer_lines(env)) == 1
    assert allowed(env)[0]["via"] == "keystroke_fallback"
    assert env.rig.sess.open_prompts() == []


def test_the_enter_waits_until_the_dialog_takes_keys(env):
    env.claude.ignores_the_hook()
    ask(env)
    env.rig.tap(CARD, "allow")
    assert env.claude.enters[0] >= 0.04 + risky_allow.SETTLE_SECONDS


def test_allow_always_is_the_same_single_yes(env):
    env.claude.ignores_the_hook()
    ask(env)
    env.rig.tap(CARD, "allow_always")
    assert env.rig.decisions[0][1] == {"behavior": "allow"}
    assert len(env.claude.enters) == 1 and env.rig.keys == []
    assert [a["action"] for a in env.audit()] == ["Allowed"]


def test_an_empty_suggestions_list_counts_too(env):
    env.claude.ignores_the_hook()
    ask(env, suggestions=())
    env.rig.tap(CARD, "allow")
    assert len(env.claude.enters) == 1


def test_the_call_that_ended_while_the_answer_was_seen_through_is_recorded_once(env):
    """The rm is done and its hook closed the prompt before the record was
    looked at again: still answered, still one record, and the session is
    not set to work again."""
    env.claude.ignores_the_hook()
    ask(env)
    perm = env.rig.sess.open_prompts()[0]

    def finished():
        perm["ran"] = True
        env.rig.sess.close_prompts(lambda p: p is perm)
        env.rig.sess.pending_permission = None
    env.claude.on_enter = finished
    env.rig.bot.registry.transition = lambda *a, **k: pytest.fail("moved the session")
    env.rig.tap(CARD, "allow")
    assert len(allowed(env)) == 1 and len(answer_lines(env)) == 1


@pytest.mark.parametrize("failed", [False, True], ids=["ran", "ran-and-failed"])
def test_the_end_of_the_call_marks_its_prompt_as_run(env, failed):
    ask(env)
    perm = env.rig.sess.open_prompts()[0]
    ran(env, failed=failed)
    assert perm["ran"] is True


def test_another_calls_end_does_not(env):
    ask(env)
    perm = env.rig.sess.open_prompts()[0]
    ran(env, command="ls", tuid="toolu_other")
    assert "ran" not in perm


# -- a Claude Code that takes the hook's answer --------------------------------------

def test_no_dialog_and_no_end_of_the_call_is_not_known(env):
    """The hook may have been enough and the rm still runs, or the dialog
    is late: aipager does not say "Allowed", and says it cannot see."""
    ask(env)
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == [] and allowed(env) == []
    assert any(UNSEEN in t for t in lines(env))


def test_a_dialog_that_comes_late_is_still_answered(env):
    env.claude.ignores_the_hook(delay=3.2)
    ask(env)
    env.rig.tap(CARD, "allow")
    assert len(env.claude.enters) == 1 and len(allowed(env)) == 1


def test_a_record_with_no_status_is_not_readable(env, monkeypatch):
    async def blank(_sess):
        return {"status": "", "waitingFor": "", "statusAt": None}
    ask(env, hook=False)
    monkeypatch.setattr(risky_allow, "_record", blank)
    env.rig.tap(CARD, "allow")
    assert any(UNSEEN in t for t in lines(env)) and not any(GONE in t for t in lines(env))


def test_the_dialog_drawn_beside_the_hook_closes_without_a_key(env):
    env.claude.open()
    ask(env)
    env.claude.after(0.3, env.claude.close)
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == []
    assert [a["via"] for a in allowed(env)] == ["hook_decision"]


def test_a_dialog_the_answer_closed_is_not_waited_out(env):
    env.claude.open()
    ask(env)
    env.claude.after(0.3, env.claude.close)
    env.rig.tap(CARD, "allow")
    assert env.claude.t < 1.0


def closing_on_the_answer(env, close):
    """*close* runs as the hook's answer goes out."""
    real = env.rig.bot._safe_answer

    async def answer(query, text=None, **kw):
        if env.rig.decisions:
            close()
        await real(query, text, **kw)
    env.rig.bot._safe_answer = answer


def test_a_dialog_gone_at_once_on_the_answer_was_taken(env):
    env.claude.open()
    ask(env)
    closing_on_the_answer(env, env.claude.close)
    env.rig.tap(CARD, "allow")
    assert [a["via"] for a in allowed(env)] == ["hook_decision"]
    assert env.claude.t < 1.0


def test_a_record_unreadable_right_after_the_answer_proves_nothing(env):
    env.claude.open()
    ask(env)
    closing_on_the_answer(env, lambda: setattr(env.claude, "readable", False))
    env.rig.tap(CARD, "allow")
    assert allowed(env) == [] and any(UNSEEN in t for t in lines(env))


def test_a_stop_as_the_dialog_beside_the_hook_closes_is_not_an_allow(env, monkeypatch):
    env.claude.open()
    ask(env)

    async def chord(_s):
        env.rig.sess.close_all_prompts()
        env.claude.close()
    monkeypatch.setattr("aipager.dtach.inject._await_chord", chord)
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == [] and allowed(env) == []


def test_a_call_that_ran_and_closed_its_prompt_before_the_enter_was_allowed(env):
    env.claude.ignores_the_hook()
    ask(env)
    perm = env.rig.sess.open_prompts()[0]

    def ended():
        perm["ran"] = True
        env.rig.sess.close_all_prompts()
    env.claude.after(1.0, ended)
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == [] and len(allowed(env)) == 1


def test_a_call_that_ran_at_once_was_allowed(env):
    """No dialog came, and the call ended (its prompt closed) meanwhile."""
    ask(env)
    perm = env.rig.sess.open_prompts()[0]

    def ended():
        perm["ran"] = True
        env.rig.sess.close_all_prompts()
    env.claude.after(0.3, ended)
    env.rig.tap(CARD, "allow")
    assert [a["via"] for a in allowed(env)] == ["hook_decision"]
    assert env.claude.t < 1.0


def test_an_old_dialog_is_not_typed_into_right_after_the_answer(env):
    """It was up long before the tap, so it may be closing on the answer."""
    env.claude.open()
    ask(env)
    env.claude.t = 10.0
    env.rig.tap(CARD, "allow")
    assert env.claude.enters[0] >= 10.0 + risky_allow.SETTLE_SECONDS


# -- never a wrong dialog ----------------------------------------------------------

def test_a_newer_dialog_gets_no_enter(env):
    """The question went away and another one is up before the key."""
    env.claude.ignores_the_hook()
    ask(env)
    env.claude.after(1.0, env.claude.open)
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == []


def test_a_dialog_that_changes_right_before_the_write_gets_no_enter(env, monkeypatch):
    env.claude.ignores_the_hook()
    ask(env)

    async def chord(_s):
        env.claude.t += 0.5
        env.claude.open()
    monkeypatch.setattr("aipager.dtach.inject._await_chord", chord)
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == []


def test_a_question_that_is_no_permission_prompt_gets_no_enter(env):
    env.claude.waiting_for = "dialog open"
    env.claude.ignores_the_hook()
    ask(env)
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == []


def test_a_no_in_the_terminal_before_the_enter_is_not_an_allow(env):
    """The dialog came after the hook's answer and went away with no key
    from here: only the call's own end would prove that it ran."""
    env.claude.ignores_the_hook()
    ask(env)
    env.claude.after(1.0, env.claude.close)
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == [] and allowed(env) == []
    assert any(GONE in t for t in lines(env))


def test_a_yes_in_the_terminal_before_the_enter_is(env):
    env.claude.ignores_the_hook()
    ask(env)
    perm = env.rig.sess.open_prompts()[0]
    env.claude.after(1.0, env.claude.close)
    env.claude.after(1.6, lambda: perm.update(ran=True))
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == [] and len(allowed(env)) == 1


def test_a_dialog_up_before_the_question_came_is_not_its_own(env):
    """Another session's held message writes the same record: an Enter
    would decline it. Nothing is sent, the hook still waits."""
    env.claude.open()
    env.claude.opened -= 5.0
    ask(env)
    q = env.rig.tap(CARD, "allow")
    assert answers(q)[0].startswith(ORDER)
    assert env.rig.decisions == [] and env.claude.enters == [] and allowed(env) == []
    assert not any("Claude Code" in t or "aipager can't" in t for t in lines(env))
    assert env.rig.sess.open_prompts()[0]["hook_reply"]


@pytest.mark.parametrize("late", [False, True], ids=["hook", "late"])
@pytest.mark.parametrize("known", ["covered", "open"])
def test_a_held_message_known_beside_it_stops_the_answer(env, late, known):
    """Even when it came in the same moment as the question."""
    ask(env, hook=not late)
    env.claude.open()
    if known == "covered":
        env.rig.sess.term_dialog_covered = {"pid": 1, "status_at": 1.0, "peer": {}, "since": 0.0}
    else:
        env.rig.sess.term_dialog = {"kind": "peer_message"}
    q = env.rig.tap(CARD, "allow")
    assert answers(q)[0].startswith(ORDER)
    assert env.claude.enters == [] and env.rig.decisions == []


def test_a_late_allow_never_answers_an_unrelated_dialog(env):
    """The dialog on screen opened neither as the prompt arrived nor as its
    hook gave up."""
    ask(env, request_id="req-1")
    env.rig.timeout("req-1")
    env.claude.t = 9.0
    env.claude.open()
    q = env.rig.tap(CARD, "allow")
    assert answers(q)[0].startswith(ORDER) and env.claude.enters == []


def test_a_prompt_closed_meanwhile_gets_no_enter(env):
    env.claude.ignores_the_hook()
    ask(env)
    env.claude.after(1.0, env.rig.sess.close_all_prompts)
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == [] and allowed(env) == []
    assert any(GONE in t for t in lines(env))


def test_a_prompt_closed_before_any_dialog_came_is_not_allowed(env):
    """A Stop right after the tap."""
    ask(env)
    env.claude.after(0.3, env.rig.sess.close_all_prompts)
    env.rig.tap(CARD, "allow")
    assert allowed(env) == [] and any(GONE in t for t in lines(env))


def test_a_stop_right_before_the_write_is_not_an_answer(env, monkeypatch):
    """Its Escape took the dialog away and the prompt is closed."""
    env.claude.ignores_the_hook()
    ask(env)

    async def chord(_s):
        env.rig.sess.close_all_prompts()
        env.claude.close()
    monkeypatch.setattr("aipager.dtach.inject._await_chord", chord)
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == [] and allowed(env) == []


def test_a_record_unreadable_right_before_the_write_is_not_an_answer(env, monkeypatch):
    env.claude.ignores_the_hook()
    ask(env)

    async def chord(_s):
        env.claude.readable = False
    monkeypatch.setattr("aipager.dtach.inject._await_chord", chord)
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == [] and allowed(env) == []
    assert any(UNSEEN in t for t in lines(env))


def test_a_prompt_closed_right_before_the_write_gets_no_enter(env, monkeypatch):
    env.claude.ignores_the_hook()
    ask(env)

    async def chord(_s):
        env.rig.sess.close_all_prompts()
    monkeypatch.setattr("aipager.dtach.inject._await_chord", chord)
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == [] and allowed(env) == []


def test_a_call_that_ran_right_before_the_write_gets_no_enter(env, monkeypatch):
    env.claude.ignores_the_hook()
    ask(env)
    perm = env.rig.sess.open_prompts()[0]

    async def chord(_s):
        perm["ran"] = True
    monkeypatch.setattr("aipager.dtach.inject._await_chord", chord)
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == [] and len(allowed(env)) == 1


# -- another prompt open beside it ----------------------------------------------------

def two(env, *, other_hook=True):
    """Claude's rm and a second one, both asked at once."""
    ask(env, request_id="req-1")
    ask(env, command="rm -rf dist/", tool_use_id="toolu_p2", request_id="req-2",
        hook=other_hook)


def test_the_other_one_still_waiting_on_its_hook_is_no_obstacle(env):
    env.claude.ignores_the_hook()
    two(env)
    env.claude.t = 3.0
    env.rig.tap(CARD, "allow")
    assert [r["request_id"] for r, _d in env.rig.decisions] == ["req-1"]
    assert len(env.claude.enters) == 1
    left = env.rig.sess.open_prompts()
    assert [p["tool_info"]["input"]["command"] for p in left] == ["rm -rf dist/"]


@pytest.mark.parametrize("how", ["no-hook", "timed-out", "about-to", "no-stamp"])
def test_one_whose_dialog_may_be_up_stops_the_answer(env, how):
    two(env, other_hook=how != "no-hook")
    other = env.rig.sess.open_prompts()[1]
    order = other["tool_info"]["order"]
    if how == "timed-out":
        order["timed_out_at"] = order["arrived"] + 1
    elif how == "about-to":
        order["arrived"] -= 17.5
    elif how == "no-stamp":
        order["arrived"] = None
    q = env.rig.tap(CARD, "allow")
    assert answers(q)[0].startswith(ORDER)
    assert env.rig.decisions == [] and env.claude.enters == []
    assert env.rig.sess.open_prompts()[0]["hook_reply"]  # its hook still waits


def test_a_dialog_that_may_be_the_other_prompts_gets_no_enter(env):
    """Both arrived as it opened: the hook is answered, no key is typed."""
    env.claude.open()
    two(env)
    env.claude.t = 3.0
    env.rig.tap(CARD, "allow")
    assert [r["request_id"] for r, _d in env.rig.decisions] == ["req-1"]
    assert env.claude.enters == [] and allowed(env) == []
    assert any(OPEN in t for t in lines(env))


def test_a_prompt_that_arrived_as_the_dialog_opened_stops_the_enter(env):
    """It asked in the very moment of the tap: the dialog may be its own."""
    env.claude.ignores_the_hook()
    two(env)
    env.claude.t = 3.0
    env.rig.sess.open_prompts()[1]["tool_info"]["order"]["arrived"] = env.claude.mono()
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == [] and allowed(env) == []


def test_the_other_ones_hook_ending_before_the_write_stops_the_enter(env, monkeypatch):
    env.claude.ignores_the_hook()
    two(env)

    async def chord(_s):
        env.rig.sess.open_prompts()[1]["hook_reply"] = None
    monkeypatch.setattr("aipager.dtach.inject._await_chord", chord)
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == [] and allowed(env) == []
    assert any(OPEN in t for t in lines(env))


def test_an_agents_open_dialog_refuses_the_typed_answer(env):
    env.rig.launch(BG)
    ask(env, hook=False)
    env.rig.agent_bash(BG, "make", hook=False)
    env.claude.open()
    q = env.rig.tap(CARD, "allow")
    assert answers(q)[0].startswith(ORDER) and env.claude.enters == []


# -- never "Allowed" when it was not ------------------------------------------------------

def test_a_dialog_that_stays_is_told_and_the_buttons_work_again(env):
    env.claude.ignores_the_hook()
    env.claude.on_enter = env.claude.stay
    ask(env)
    env.claude.t = 10.0  # its dialog opens long after the prompt came
    env.rig.tap(CARD, "allow")
    assert allowed(env) == [] and answer_lines(env) == []
    assert [OPEN in t for t in lines(env)] == [True]
    assert len(env.rig.sess.open_prompts()) == 1
    env.claude.on_enter = env.claude.close
    env.rig.tap(CARD, "allow")
    assert len(env.claude.enters) == 2 and len(allowed(env)) == 1
    assert len(env.rig.decisions) == 1  # the hook was answered once


def test_a_dialog_that_closes_a_while_after_the_enter_was_allowed(env):
    env.claude.ignores_the_hook()
    env.claude.on_enter = lambda: env.claude.after(1.0, env.claude.close)
    ask(env)
    env.rig.tap(CARD, "allow")
    assert len(allowed(env)) == 1


def test_a_key_that_could_not_be_written_is_told(env):
    env.claude.ignores_the_hook()
    env.claude.write_ok = False
    ask(env)
    env.rig.tap(CARD, "allow")
    assert allowed(env) == [] and any(OPEN in t for t in lines(env))


def test_an_unreadable_record_types_nothing_and_says_so(env):
    env.claude.readable = False
    ask(env)
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == [] and allowed(env) == []
    assert any(UNSEEN in t for t in lines(env))


def test_a_record_unreadable_after_the_enter_is_not_an_answer(env):
    env.claude.ignores_the_hook()
    env.claude.on_enter = lambda: setattr(env.claude, "readable", False)
    ask(env)
    env.rig.tap(CARD, "allow")
    assert allowed(env) == [] and any(UNSEEN in t for t in lines(env))


def test_a_record_unreadable_for_a_moment_does_not_count_as_gone(env):
    env.claude.ignores_the_hook()
    ask(env)
    env.claude.after(0.5, lambda: setattr(env.claude, "readable", False))
    env.claude.after(1.0, lambda: setattr(env.claude, "readable", True))
    env.rig.tap(CARD, "allow")
    assert len(env.claude.enters) == 1 and len(allowed(env)) == 1


# -- the hook's own wait is over ------------------------------------------------------------

def test_a_late_allow_answers_the_dialog_on_screen(env):
    ask(env, request_id="req-1")
    env.rig.timeout("req-1")
    env.claude.open()
    env.claude.t = 5.0
    q = env.rig.tap(CARD, "allow")
    assert answers(q)[0] == SENDING
    assert env.rig.decisions == [] and env.claude.enters == [5.0]
    assert [a["via"] for a in allowed(env)] == ["keystroke_fallback"]


def test_a_late_allow_with_no_dialog_on_screen_types_nothing(env):
    ask(env, hook=False)
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == [] and allowed(env) == []
    assert any(GONE in t for t in lines(env))


def test_a_late_allow_whose_dialog_goes_away_first_is_not_allowed(env):
    """Answered in the terminal in that moment, perhaps with No."""
    ask(env, hook=False)
    env.claude.open()
    env.claude.after(0.5, env.claude.close)
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == [] and allowed(env) == []
    assert any(GONE in t for t in lines(env))


def test_a_hook_that_took_nothing_goes_on_as_a_late_allow(env):
    env.rig.hook_ok = False
    ask(env)
    env.claude.open()
    env.claude.t = 5.0
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == [5.0] and len(allowed(env)) == 1


def test_a_hook_whose_end_was_never_told_goes_on_as_a_late_allow(env):
    """The timeout's datagram was lost; the dialog came when the wait ended."""
    ask(env)
    env.claude.t = 20.0
    env.claude.open()
    env.claude.t = 25.0
    env.rig.tap(CARD, "allow")
    assert env.rig.decisions == [] and env.claude.enters == [25.0]
    assert len(allowed(env)) == 1


@pytest.mark.parametrize("opened,typed", [(0.5, True), (20.5, True), (-5.0, False), (40.0, False)],
                         ids=["as-shown", "after-the-hook", "before", "much-later"])
def test_a_prompt_a_restart_brought_back_answers_only_its_own_dialog(
        env, mk_bot, monkeypatch, run_async, opened, typed):
    env.call()
    ask(env)
    again = restart(env, mk_bot, monkeypatch, run_async)
    perm = again.rig.sess.open_prompts()[0]
    assert risky_allow.applies(perm) is True
    env.claude.opened = perm["shown_wall"] + opened
    env.claude.wall = lambda: perm["shown_wall"] + 60.0 + env.claude.t
    monkeypatch.setattr(risky_allow, "_now_wall", env.claude.wall)
    again.rig.tap(CARD, "allow")
    assert bool(env.claude.enters) is typed
    assert bool(allowed(env)) is typed


# -- only that question ------------------------------------------------------------------

@pytest.mark.parametrize("kw,verb", [
    ({"mode": "bypassPermissions", "suggestions": ()}, "allow"),
    ({"mode": "default", "suggestions": ()}, "allow"),
    ({"command": "ls"}, "allow"),
    ({}, "deny"),
], ids=["full-access", "ask", "no-removal", "deny"])
def test_every_other_answer_goes_as_before(env, kw, verb):
    env.claude.ignores_the_hook()
    ask(env, **kw)
    q = env.rig.tap(CARD, verb)
    assert len(env.rig.decisions) == 1 and env.claude.enters == []
    assert env.claude.t == 0.0  # nothing was waited for
    assert answers(q)[0] in ("Allowed [api]", "Denied [api]")


def test_a_parked_session_gets_no_key(env, monkeypatch):
    monkeypatch.setattr("aipager.bot.callbacks._parked", lambda _s: True)
    ask(env, hook=False)
    env.claude.open()
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == [] and allowed(env) == []
