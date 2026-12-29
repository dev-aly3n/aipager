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


def call(env, command=RM, tuid="toolu_p1"):
    """The call's PreToolUse, which Claude Code runs before any question."""
    env.hook("PreToolUse", tool_name="Bash", tool_use_id=tuid,
             tool_input={"command": command, "description": command})


def ask(env, *, called=True, **kw):
    kw.setdefault("mode", "auto")
    kw.setdefault("suggestions", None)  # as 2.1.358 sends it in Auto
    if called:
        call(env, kw.get("command", RM), kw.get("tool_use_id", "toolu_p1"))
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
    call(env)
    call(env, "rm -rf dist/", "toolu_p2")
    ask(env, called=False, request_id="req-1")
    ask(env, called=False, command="rm -rf dist/", tool_use_id="toolu_p2",
        request_id="req-2", hook=other_hook)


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
    env.claude.open()  # beside the hook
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


@pytest.mark.parametrize("opened,typed", [(-1.0, True), (1.0, True), (-3.0, False), (3.0, False)],
                         ids=["just-before", "just-after", "before", "later"])
def test_a_prompt_a_restart_brought_back_answers_only_its_own_dialog(
        env, mk_bot, monkeypatch, run_async, opened, typed):
    """Its countdown starts when its hook gives up, and so does the dialog."""
    env.call()
    ask(env)
    again = restart(env, mk_bot, monkeypatch, run_async)
    perm = again.rig.sess.open_prompts()[0]
    assert risky_allow.applies(perm) is True
    starts = perm["tool_info"]["rm_clock"]["refuse_at"] - 120.0
    env.claude.opened = starts + opened
    monkeypatch.setattr(risky_allow, "_now_wall", lambda: starts + 30.0 + env.claude.t)
    again.rig.tap(CARD, "allow")
    assert bool(env.claude.enters) is typed
    assert bool(allowed(env)) is typed


def test_after_a_restart_a_dialog_beside_a_waiting_hook_is_not_known(
        env, mk_bot, monkeypatch, run_async):
    """Its hook still waits, so the dialog on screen is not proven its own."""
    env.call()
    ask(env)
    again = restart(env, mk_bot, monkeypatch, run_async)
    perm = again.rig.sess.open_prompts()[0]
    starts = perm["tool_info"]["rm_clock"]["refuse_at"] - 120.0
    env.claude.opened = starts - 1.0
    monkeypatch.setattr(risky_allow, "_now_wall", lambda: starts - 0.5 + env.claude.t)
    q = again.rig.tap(CARD, "allow")
    assert answers(q)[0].startswith(ORDER)
    assert again.rig.decisions == [] and env.claude.enters == []


def test_a_question_whose_hook_never_waited_has_its_dialog_right_after(env):
    ask(env, hook=False)
    env.claude.open()
    env.claude.opened += 1.0
    env.claude.t = 5.0
    env.rig.tap(CARD, "allow")
    assert env.claude.enters == [5.0] and len(allowed(env)) == 1


# -- the moments a dialog may have opened in --------------------------------------------

def shift(perm, called, arrived):
    """The call's PreToolUse and its question came this long ago."""
    perm["tool_info"]["rm_called"] -= called
    perm["tool_info"]["order"]["arrived"] -= arrived


def test_a_slow_hook_does_not_hide_its_own_dialog(env):
    """A loaded machine: the dialog drew 4 s before its hook reached aipager."""
    ask(env)
    shift(env.rig.sess.open_prompts()[0], 4.2, 0.0)
    env.claude.open()
    env.claude.opened -= 4.0
    closing_on_the_answer(env, env.claude.close)
    env.rig.tap(CARD, "allow")
    assert [a["via"] for a in allowed(env)] == ["hook_decision"]


@pytest.mark.parametrize("late", [False, True], ids=["hook", "late"])
def test_a_dialog_just_before_the_call_is_not_its_own(env, late):
    """Another session's message, held 1 s before the rm was even called."""
    ask(env, request_id="req-1")
    if late:
        env.rig.timeout("req-1")
        env.rig.sess.open_prompts()[0]["tool_info"]["order"]["timed_out_at"] += 20.0
    env.claude.open()
    env.claude.opened -= 1.0
    env.claude.t = 25.0 if late else 0.0
    q = env.rig.tap(CARD, "allow")
    assert answers(q)[0].startswith(ORDER)
    assert env.rig.decisions == [] and env.claude.enters == [] and allowed(env) == []


def test_a_dialog_beside_a_call_nobody_saw_is_not_taken_for_its_own(env):
    """aipager started between the call and its question."""
    ask(env, called=False)
    env.claude.open()
    q = env.rig.tap(CARD, "allow")
    assert answers(q)[0].startswith(ORDER) and env.rig.decisions == []


def test_an_earlier_call_of_the_same_command_does_not_count(env):
    """This call's PreToolUse never reached aipager, the same command's of
    5 minutes ago did: a held message in between is not its dialog."""
    call(env)
    env.rig.sess.removal_calls = {k: v - 300.0 for k, v in env.rig.sess.removal_calls.items()}
    ask(env, called=False)
    env.claude.open()
    env.claude.opened -= 60.0
    q = env.rig.tap(CARD, "allow")
    assert answers(q)[0].startswith(ORDER)
    assert env.rig.decisions == [] and allowed(env) == []


@pytest.mark.parametrize("before,own", [(9.5, True), (10.5, False)])
def test_how_long_a_call_may_take_to_ask(env, before, own):
    ask(env)
    shift(env.rig.sess.open_prompts()[0], before, 0.0)
    env.claude.open()
    closing_on_the_answer(env, env.claude.close)
    env.rig.tap(CARD, "allow")
    assert bool(allowed(env)) is own


def test_the_same_command_again_counts_from_its_latest_call(env):
    call(env)
    env.rig.sess.removal_calls = {k: v - 300.0 for k, v in env.rig.sess.removal_calls.items()}
    ask(env)
    env.claude.open()
    closing_on_the_answer(env, env.claude.close)
    env.rig.tap(CARD, "allow")
    assert [a["via"] for a in allowed(env)] == ["hook_decision"]


@pytest.mark.parametrize("when", ["at-once", "later"])
def test_a_dialog_that_may_be_an_agents_proves_nothing_by_going_away(env, when):
    """An agent's prompt came up in the same moment, its hook gave up."""
    env.rig.launch(BG)
    call(env)
    env.rig.agent_bash(BG, "make", request_id="req-bg")
    ask(env, called=False)
    env.rig.timeout("req-bg")
    env.claude.open()
    if when == "at-once":
        closing_on_the_answer(env, env.claude.close)
    else:
        env.claude.after(0.5, env.claude.close)
    rm = [m["msg_id"] for m in env.rig.prompt_messages()][-1]
    env.rig.tap(rm, "allow")
    assert [d["behavior"] for _r, d in env.rig.decisions] == ["allow"]
    assert env.claude.enters == [] and allowed(env) == []
    assert any(UNSEEN in t for t in lines(env))


def test_a_dialog_up_before_the_first_answer_does_not_count_on_the_second_tap(env):
    ask(env)
    env.rig.tap(CARD, "allow")   # no dialog came: "can't see"
    env.claude.opened = risky_allow._wall(
        env.rig.sess.open_prompts()[0]["risky_answered"]) - 3.0
    q = env.rig.tap(CARD, "allow")
    assert answers(q)[0].startswith(ORDER) and env.claude.enters == []


def test_only_calls_that_run_a_removal_are_noted_and_few(env):
    call(env, "ls", "toolu_ls")
    assert env.rig.sess.removal_calls == {}
    for n in range(12):
        call(env, f"rm -rf d{n}", f"toolu_{n}")
    assert len(env.rig.sess.removal_calls) == 8
    call(env, "rm -rf d11", "toolu_again")
    assert len(env.rig.sess.removal_calls) == 8


def test_a_dialog_that_came_after_aipager_gave_up_waiting_can_still_be_answered(env):
    env.claude.ignores_the_hook(delay=6.0)
    ask(env)
    env.claude.t = 3.0
    env.rig.tap(CARD, "allow")
    assert allowed(env) == [] and any(UNSEEN in t for t in lines(env))
    env.claude.t = 9.5
    env.claude.opened = env.claude.wall()  # drawn 6.5 s after the answer
    env.claude.t = 14.0
    env.rig.tap(CARD, "allow")
    assert len(env.claude.enters) == 1 and len(allowed(env)) == 1


def test_a_dialog_long_after_the_answer_is_not_its_own(env):
    ask(env)
    env.rig.tap(CARD, "allow")
    env.claude.t = 30.0
    env.claude.open()
    q = env.rig.tap(CARD, "allow")
    assert answers(q)[0].startswith(ORDER) and env.claude.enters == []


def test_an_answer_that_was_not_taken_moves_the_refusal_time(env):
    env.claude.ignores_the_hook()
    env.claude.on_enter = env.claude.stay
    ask(env)
    clock = env.rig.sess.open_prompts()[0]["tool_info"]["rm_clock"]
    assert clock["refuse_at"] == env.wall.t + 140.0
    env.wall.t += 5.0
    env.rig.tap(CARD, "allow")
    assert clock["refuse_at"] == env.wall.t + 120.0


def test_an_answer_never_moves_the_refusal_time_back(env):
    env.claude.ignores_the_hook()
    env.claude.on_enter = env.claude.stay
    ask(env, suggestions=())
    clock = env.rig.sess.open_prompts()[0]["tool_info"]["rm_clock"]
    env.wall.t += 5.0
    env.rig.tap(CARD, "allow")
    assert clock["refuse_at"] == env.wall.t + 115.0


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
