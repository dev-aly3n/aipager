"""Black-box tests, iteration 5: the still-running parse is fast on large
pathological prompts, keeps its small-input meaning at scale, and its one
accepted gap fails safe on the rights path.

Orchestrator decisions in force:
(1) a report's rights count every notification block, quoted ones too,
    and the strictest wins (fail closed);
(2) a genuine batched pause after an earlier block whose result holds a
    literal ``</result>``, ``<result>`` or an unclosed quoted block may be
    lost: the job closes, no agent is revived, launch rights are kept, the
    owner's turn is not halted. Iteration 6 widens it to a pause in the
    middle of a batch before a LATER report whose result holds a lone
    ``</result>`` (tester-iter5-001): it reads as an enclosing quoted
    result's own close, so the parser is not loosened for it;
(3) ``still_running_task_ids`` / ``still_running_notes`` parse a ~250 KB
    pathological prompt in well under 0.5 s.

Surfaces (entrypoints.md): ``agent_tree.still_running_task_ids`` /
``still_running_notes``, the daemon's UserPromptSubmit path
(``tests/two_prompts_rig``), the mid-turn queue lines
(``tests/agents_line_waiting_bb``), and the hook body (``run_hook``).
Times are read with ``time.perf_counter``; nothing is patched for them.
"""

from __future__ import annotations

import importlib.util
import json
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from aipager import agent_tree
from aipager import policy_snapshot as ps
from aipager.dtach import enforce
from aipager.state import Status
from tests import agents_line_waiting_bb as h
from tests.agents_line_waiting_bb import dtach_side, vloop, wire  # noqa: F401

X = "a0000000000000061"
Y = "a0000000000000062"
Z = "a0000000000000063"
KIND = "ship-developer"
SIZE = 250_000
BOUND = 0.5

PAUSE_NOTE = (
    "<note>This agent stopped with background work of its own still running. It "
    "may resume on its own when that work completes or reports, and the same "
    "task-id notifies again if it does; the result below may be interim.</note>")
FINISHED_NOTE = (
    "<note>A task-notification fires each time this agent stops with no live "
    "background children of its own. If you are waiting on this agent, act on "
    "the result below.</note>")


def _head(tid: str, summary: str) -> str:
    return (f"<task-notification>\n<task-id>{tid}</task-id>\n"
            f"<output-file>/home/alice/.claude/tasks/{tid}.output</output-file>\n"
            "<status>completed</status>\n"
            f"<summary>Agent \"Ship it\" {summary}</summary>\n")


def pause_block(tid: str, result: str | None = "Waiting on the build.", *,
                close_result: bool = True, close_block: bool = True) -> str:
    body = _head(tid, "is waiting on its own background work") + PAUSE_NOTE + "\n"
    if result is not None:
        body += f"<result>{result}" + ("</result>" if close_result else "") + "\n"
    return body + ("</task-notification>" if close_block else "")


def finished_block(tid: str, result: str = "Shipped.", *,
                   close_result: bool = True) -> str:
    return (_head(tid, "finished") + FINISHED_NOTE + "\n"
            + f"<result>{result}" + ("</result>" if close_result else "")
            + "\n</task-notification>")


def quoting(tid: str, quoted: str, **kw) -> str:
    return finished_block(tid, "The notification looked like this:\n" + quoted
                          + "\nThat is handled now.", **kw)


def other(i: int) -> str:
    """A neutral agent id that is never X, Y or Z."""
    return f"b{i:016d}"


def fill(unit: str, size: int = SIZE) -> str:
    return unit * (size // len(unit) + 1)


def joined(make, size: int = SIZE) -> str:
    parts, n, i = [], 0, 0
    while n < size:
        part = make(i)
        parts.append(part)
        n += len(part) + 1
        i += 1
    return "\n".join(parts)


PROSE = fill("The build is still running; the parser test waits on it. ")


def _deep(levels: int) -> str:
    text = pause_block(X)
    for i in range(levels):
        text = quoting(other(i), text)
    return text


def _soup(size: int = SIZE, seed: int = 5) -> str:
    rnd = random.Random(seed)
    tokens = ["<result>", "</result>", "<task-notification>\n", "</task-notification>\n",
              f"<task-id>{other(1)}</task-id>\n", "<tool-use-id>toolu_soup</tool-use-id>\n",
              PAUSE_NOTE, FINISHED_NOTE, "<", ">", "text ", "\n", "<result", "</task-"]
    out, n = [], 0
    while n < size:
        t = rnd.choice(tokens)
        out.append(t)
        n += len(t)
    return "".join(out)


# ~250 KB pathological prompts (decision 3).
SHAPES = {
    "open-results": lambda s=SIZE: fill("<result>", s),
    "close-results": lambda s=SIZE: fill("</result>", s),
    "result-pairs": lambda s=SIZE: fill("<result></result>", s),
    "open-blocks": lambda s=SIZE: fill("<task-notification>\n", s),
    "close-blocks": lambda s=SIZE: fill("</task-notification>\n", s),
    "open-block-open-result": lambda s=SIZE: fill("<task-notification>\n<result>", s),
    "close-result-close-block": lambda s=SIZE: fill("</result>\n</task-notification>\n", s),
    "headers-only": lambda s=SIZE: fill(f"<task-notification>\n<task-id>{X}</task-id>\n", s),
    "pause-headers-unclosed": lambda s=SIZE: fill(
        pause_block(X, close_result=False, close_block=False), s),
    "pause-notes-no-result": lambda s=SIZE: fill(pause_block(X, None, close_block=False), s),
    "batch-lookalike": lambda s=SIZE: fill(
        "</result>\n</task-notification>\n"
        + pause_block(X, "x", close_result=False, close_block=False).rsplit("x", 1)[0], s),
    "many-pause-blocks": lambda s=SIZE: joined(lambda i: pause_block(other(i)), s),
    "many-finished-blocks": lambda s=SIZE: joined(lambda i: finished_block(other(i)), s),
    "alternating-x-blocks": lambda s=SIZE: joined(
        lambda i: pause_block(X) if i % 2 else finished_block(X), s),
    "deep-nesting": lambda s=SIZE: _deep(max(1, s // 420)),
    "notes-only": lambda s=SIZE: fill(PAUSE_NOTE, s),
    "task-id-tags": lambda s=SIZE: fill("<task-id>", s),
    "unfinished-tags": lambda s=SIZE: fill("<task-notification<result</result", s),
    "lt-only": lambda s=SIZE: fill("<", s),
    "tag-soup": lambda s=SIZE: _soup(s),
    "one-pause-huge-result-of-stray-closes": lambda s=SIZE: pause_block(
        X, fill("</result>\n</task-notification>\n", s)),
    "one-finished-quoting-many-pauses": lambda s=SIZE: finished_block(
        Y, joined(lambda i: pause_block(X if i % 3 == 0 else other(i)), s)),
}

PARSERS = {
    "task-ids": agent_tree.still_running_task_ids,
    "notes": agent_tree.still_running_notes,
}


def best_time(fn, text: str, runs: int = 3) -> float:
    best = float("inf")
    for _ in range(runs):
        t0 = time.perf_counter()
        fn(text)
        best = min(best, time.perf_counter() - t0)
    return best


# ---- (3) parse time -----------------------------------------------------------------------------

@pytest.mark.parametrize("shape", list(SHAPES))
def test_perf_the_pathological_shape_is_large(shape):
    assert len(SHAPES[shape]()) >= SIZE * 0.95


@pytest.mark.parametrize("parser", list(PARSERS))
@pytest.mark.parametrize("shape", list(SHAPES))
def test_perf_a_250kb_pathological_prompt_parses_under_half_a_second(shape, parser):
    assert best_time(PARSERS[parser], SHAPES[shape]()) < BOUND


@pytest.mark.parametrize("parser", list(PARSERS))
@pytest.mark.parametrize("shape", list(SHAPES))
def test_perf_a_1mb_pathological_prompt_parses_under_two_seconds(shape, parser):
    """Linear time: four times the size stays within four times the bound."""
    assert best_time(PARSERS[parser], SHAPES[shape](4 * SIZE), runs=1) < 4 * BOUND


@pytest.mark.parametrize("parser", list(PARSERS))
@pytest.mark.parametrize("shape", list(SHAPES))
def test_perf_a_pathological_prompt_returns_a_list(shape, parser):
    assert isinstance(PARSERS[parser](SHAPES[shape]()), list)


# ---- small-input meaning at scale ---------------------------------------------------------------

# One genuine top-level pause of X at the very START of a huge prompt:
# its own result is huge and names no other agent as a top-level block.
HUGE_RESULTS = {
    "prose": lambda: PROSE,
    "open-results": lambda: fill("<result>"),
    "close-results": lambda: fill("</result>"),
    "result-pairs": lambda: fill("<result></result>"),
    "close-blocks": lambda: fill("</task-notification>\n"),
    "open-blocks": lambda: fill("<task-notification>\n"),
    "quoted-other-pauses": lambda: joined(lambda i: pause_block(other(i))),
    "quoted-other-finished": lambda: joined(lambda i: finished_block(other(i))),
    "quoted-deep-other-pause": lambda: quoting(Y, quoting(Z, pause_block(other(1))))
    + PROSE,
}


def x_pause_with(result_kind: str) -> str:
    return pause_block(X, HUGE_RESULTS[result_kind]())


@pytest.mark.parametrize("kind", list(HUGE_RESULTS))
def test_big_a_genuine_single_pause_at_the_start_is_found(kind):
    assert X in agent_tree.still_running_task_ids(x_pause_with(kind))


@pytest.mark.parametrize("kind", list(HUGE_RESULTS))
def test_big_a_genuine_single_pause_at_the_start_is_found_once(kind):
    assert agent_tree.still_running_task_ids(x_pause_with(kind)).count(X) == 1


@pytest.mark.parametrize("kind", ["prose", "open-results", "quoted-other-pauses",
                                  "quoted-other-finished", "quoted-deep-other-pause"])
def test_big_a_genuine_single_pause_names_no_quoted_agent(kind):
    assert agent_tree.still_running_task_ids(x_pause_with(kind)) == [X]


@pytest.mark.parametrize("kind", list(HUGE_RESULTS))
def test_big_notes_name_the_genuine_pause(kind):
    assert X in [tid for tid, _ in agent_tree.still_running_notes(x_pause_with(kind))]


@pytest.mark.parametrize("kind", ["prose", "open-results", "quoted-other-pauses"])
def test_big_a_pause_after_a_huge_plain_prefix_batch_is_found(kind):
    """A batch: many genuine finished blocks of other agents, then X's pause."""
    prefix = joined(lambda i: finished_block(other(i)))
    assert X in agent_tree.still_running_task_ids(prefix + "\n" + x_pause_with(kind))


# A pause of X quoted deep inside a huge result: never recognised.
QUOTED_DEEP = {
    "start": lambda: finished_block(Y, pause_block(X) + "\n" + PROSE),
    "middle": lambda: finished_block(Y, PROSE + "\n" + pause_block(X) + "\n" + PROSE),
    "end": lambda: finished_block(Y, PROSE + "\n" + pause_block(X)),
    "depth-2-in-prose": lambda: finished_block(
        Y, PROSE + quoting(Z, pause_block(X)) + PROSE),
    "depth-200": lambda: quoting(Y, _deep(200)),
    "depth-600": lambda: quoting(Y, _deep(600)),
    "repeated-quoted-pauses": lambda: finished_block(
        Y, joined(lambda i: pause_block(X))),
    "repeated-unclosed-pauses": lambda: finished_block(
        Y, fill(pause_block(X, close_block=False) + "\n")),
    "unclosed-outer-result": lambda: finished_block(
        Y, PROSE + pause_block(X) + PROSE, close_result=False),
    "after-many-open-results": lambda: finished_block(
        Y, fill("<result>") + pause_block(X)),
}


@pytest.mark.parametrize("shape", list(QUOTED_DEEP))
def test_big_a_pause_quoted_inside_a_huge_result_is_not_found(shape):
    assert X not in agent_tree.still_running_task_ids(QUOTED_DEEP[shape]())


@pytest.mark.parametrize("shape", list(QUOTED_DEEP))
def test_big_a_huge_quoting_report_never_names_its_own_agent(shape):
    assert Y not in agent_tree.still_running_task_ids(QUOTED_DEEP[shape]())


@pytest.mark.parametrize("shape", list(QUOTED_DEEP))
def test_big_notes_name_no_quoted_pause(shape):
    assert X not in [tid for tid, _ in agent_tree.still_running_notes(QUOTED_DEEP[shape]())]


@pytest.mark.parametrize("shape", list(QUOTED_DEEP))
def test_big_a_quoted_pause_parses_under_half_a_second(shape):
    assert best_time(agent_tree.still_running_task_ids, QUOTED_DEEP[shape]()) < BOUND


# Small batches from iteration 4, padded with hundreds of genuine finished
# blocks of other agents before or after: same answer as unpadded.
SMALL_KEPT = {
    "pause-only": lambda: pause_block(X),
    "pause-then-finished": lambda: pause_block(X) + "\n" + finished_block(Y),
    "finished-then-pause": lambda: finished_block(Y) + "\n" + pause_block(X),
    "pause-then-quoting-finished-x": lambda: (
        pause_block(X) + "\n" + quoting(Y, finished_block(X))),
    "quoting-finished-x-then-pause": lambda: (
        quoting(Y, finished_block(X)) + "\n" + pause_block(X)),
    "pause-then-quoted-close-tags": lambda: (
        pause_block(X) + "\n"
        + finished_block(Y, "a stray </result> and </task-notification> in prose")),
}
SMALL_QUOTED = {
    "depth-1": lambda: quoting(Y, pause_block(X)),
    "depth-2": lambda: quoting(Y, quoting(Z, pause_block(X))),
    "quoted-block-unclosed": lambda: quoting(Y, pause_block(X, close_block=False)),
    "outer-result-unclosed": lambda: quoting(Y, pause_block(X), close_result=False),
}
PADDING = lambda: joined(lambda i: finished_block(other(i)))  # noqa: E731


def padded(text: str, where: str) -> str:
    return PADDING() + "\n" + text if where == "before" else text + "\n" + PADDING()


# Padding BEFORE "pause, then a report with a lone </result>" makes the
# pause a batch's middle block: the later lone </result> then reads as an
# enclosing quoted result's close and the pause is lost, the accepted
# fail-safe (tester-iter5-001, same class as decision (2)).
PADDED_LOST = {("pause-then-quoted-close-tags", "before")}
PADDED_KEPT = [pytest.param(c, w, id=f"{c}-{w}")
               for c in SMALL_KEPT for w in ("before", "after")
               if (c, w) not in PADDED_LOST]


@pytest.mark.parametrize(("case", "where"), PADDED_KEPT)
def test_big_padded_kept_batch_gives_the_small_answer(case, where):
    small = set(agent_tree.still_running_task_ids(SMALL_KEPT[case]())) & {X, Y, Z}
    big = set(agent_tree.still_running_task_ids(padded(SMALL_KEPT[case](), where)))
    assert big & {X, Y, Z} == small


@pytest.mark.parametrize(("case", "where"), PADDED_KEPT)
def test_big_padded_kept_batch_finds_x(case, where):
    assert X in agent_tree.still_running_task_ids(padded(SMALL_KEPT[case](), where))


@pytest.mark.parametrize(("case", "where"), sorted(PADDED_LOST),
                         ids=[f"{c}-{w}" for c, w in sorted(PADDED_LOST)])
def test_big_padded_lost_batch_names_no_one_but_x(case, where):
    """Padding can only lose the pause, never name anyone new."""
    small = set(agent_tree.still_running_task_ids(SMALL_KEPT[case]()))
    big = set(agent_tree.still_running_task_ids(padded(SMALL_KEPT[case](), where)))
    assert big <= small <= {X}


@pytest.mark.parametrize(("case", "where"), sorted(PADDED_LOST),
                         ids=[f"{c}-{w}" for c, w in sorted(PADDED_LOST)])
def test_ups_padded_lost_batch_revives_no_one_and_closes(rig, case, where):
    sess = batched(rig, padded(SMALL_KEPT[case](), where))
    assert Y not in sess.active_subagents
    rig.hook("SubagentStart", agent_id=X, agent_type=KIND)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=finished_block(X))
    stop(rig, "Shipped.", background_tasks=[])
    assert not ({X, Y} & set(sess.active_subagents))
    assert not sess.job_background_open()


@pytest.mark.parametrize("where", ["before", "after"])
@pytest.mark.parametrize("case", list(SMALL_QUOTED))
def test_big_padded_quoted_pause_is_still_not_found(case, where):
    assert X not in agent_tree.still_running_task_ids(padded(SMALL_QUOTED[case](), where))


# A pause in the MIDDLE of a batch, before a report whose prose holds a
# stray tag. A later stray <result> leaves it found. A later lone
# </result> reads exactly as an enclosing quoted result's own close, so
# the pause may be lost: accepted as the same fail-safe class as decision
# (2) (tester-iter5-001). The parser is never loosened for it: quoted text
# must never revive an agent more easily.
MIDDLE_PAUSE = {
    "finished-pause-stray-open": lambda: (
        finished_block(Z) + "\n" + pause_block(X) + "\n"
        + finished_block(Y, "it read <result> early")),
}
# case -> (prompt, the ids it may name). Z's pause in pause-pause is the
# batch's first block (trusted), so it is kept.
MIDDLE_LOST = {
    "finished-pause-stray-close": (lambda: (
        finished_block(Z) + "\n" + pause_block(X) + "\n"
        + finished_block(Y, "a stray </result> in prose")), {X}),
    "pause-pause-stray-close": (lambda: (
        pause_block(Z) + "\n" + pause_block(X) + "\n"
        + finished_block(Y, "a stray </result> in prose")), {X, Z}),
    "finished-pause-stray-close-tags": (lambda: (
        finished_block(Z) + "\n" + pause_block(X) + "\n"
        + finished_block(Y, "a stray </result> and </task-notification> in prose")), {X}),
}


@pytest.mark.parametrize("case", list(MIDDLE_PAUSE))
def test_parser_a_middle_pause_before_a_stray_tag_report_is_found(case):
    assert X in agent_tree.still_running_task_ids(MIDDLE_PAUSE[case]())


@pytest.mark.parametrize("case", list(MIDDLE_LOST))
def test_parser_a_middle_pause_before_a_lone_close_names_no_one_else(case):
    make, allowed = MIDDLE_LOST[case]
    ids = agent_tree.still_running_task_ids(make())
    assert set(ids) <= allowed
    assert len(ids) == len(set(ids))


def test_parser_a_trusted_first_pause_survives_a_later_lone_close():
    """The loss is the middle pause only: the batch's first block keeps
    its pause."""
    make, _ = MIDDLE_LOST["pause-pause-stray-close"]
    assert Z in agent_tree.still_running_task_ids(make())


def test_big_a_batch_of_many_genuine_pauses_names_every_agent():
    ids = [other(i) for i in range(1500)]
    text = "\n".join(pause_block(a) for a in ids)
    assert set(agent_tree.still_running_task_ids(text)) == set(ids)


def test_big_a_batch_of_many_genuine_pauses_parses_under_half_a_second():
    text = "\n".join(pause_block(other(i)) for i in range(1500))
    assert best_time(agent_tree.still_running_task_ids, text) < BOUND


@pytest.mark.parametrize("last", ["pause", "finished"])
def test_big_the_last_of_many_x_notifications_decides(last):
    """X stopped and resumed hundreds of times in one queue: the last says."""
    blocks = [pause_block(X) if i % 2 else finished_block(X) for i in range(800)]
    blocks.append(pause_block(X) if last == "pause" else finished_block(X))
    found = X in agent_tree.still_running_task_ids("\n".join(blocks))
    assert found is (last == "pause")


# ---- daemon UserPromptSubmit path at scale ------------------------------------------------------

def tasks(*agents) -> list[dict]:
    return [{"id": a, "type": "subagent", "status": "running",
             "description": "Ship it"} for a in agents]


def stop(rig, answer="ok", **fields):
    rig.hook("Stop", stop_hook_active=False, last_assistant_message=answer, **fields)


def launched(rig, *agents):
    sess = rig.sess
    sess.status = Status.IDLE
    rig.hook("UserPromptSubmit", prompt="ship the settings fix")
    for a in agents:
        rig.launch(a, agent_type=KIND)
    stop(rig, "Started.", background_tasks=tasks(*agents))
    return sess


def batched(rig, prompt):
    sess = launched(rig, X, Y)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("SubagentStop", agent_id=Y, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=prompt)
    stop(rig, "One waits.", background_tasks=[])
    return sess


BIG_KEPT_UPS = {
    "pause-huge-prose-then-finished": lambda: (
        x_pause_with("prose") + "\n" + finished_block(Y, PROSE)),
    "pause-huge-stray-closes-then-finished": lambda: (
        x_pause_with("close-results") + "\n" + finished_block(Y)),
    "huge-finished-then-pause": lambda: finished_block(Y, PROSE) + "\n" + pause_block(X),
}


@pytest.mark.parametrize("case", list(BIG_KEPT_UPS))
def test_ups_big_genuine_pause_keeps_the_agent_in_the_job(rig, case):
    sess = batched(rig, BIG_KEPT_UPS[case]())
    assert X in sess.active_subagents


@pytest.mark.parametrize("case", list(BIG_KEPT_UPS))
def test_ups_big_genuine_pause_keeps_the_job_open(rig, case):
    sess = batched(rig, BIG_KEPT_UPS[case]())
    assert sess.job_background_open()


def _middle_batch(rig, prompt):
    sess = launched(rig, X, Y, Z)
    for a in (X, Y, Z):
        rig.hook("SubagentStop", agent_id=a, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=prompt)
    stop(rig, "One waits.", background_tasks=[])
    return sess


@pytest.mark.parametrize("case", list(MIDDLE_PAUSE))
def test_ups_a_middle_pause_before_a_stray_tag_report_keeps_the_agent_in_the_job(rig, case):
    sess = _middle_batch(rig, MIDDLE_PAUSE[case]())
    assert X in sess.active_subagents


@pytest.mark.parametrize("case", list(MIDDLE_LOST))
def test_ups_a_middle_pause_before_a_lone_close_revives_no_one_else(rig, case):
    make, allowed = MIDDLE_LOST[case]
    sess = _middle_batch(rig, make())
    assert not ({X, Y, Z} - allowed) & set(sess.active_subagents)
    assert not sess.agent_waits_on_own_work(Y)


@pytest.mark.parametrize("case", list(MIDDLE_LOST))
def test_ups_a_middle_pause_before_a_lone_close_ends_cleanly_after_x_reports(rig, case):
    """X resumes and reports finished: X and Y are gone; the job closes
    unless Z's trusted pause still holds it open."""
    make, allowed = MIDDLE_LOST[case]
    sess = _middle_batch(rig, make())
    rig.hook("SubagentStart", agent_id=X, agent_type=KIND)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=finished_block(X))
    stop(rig, "Shipped.", background_tasks=[])
    assert not ({X, Y} & set(sess.active_subagents))
    assert sess.job_background_open() == (Z in allowed)


@pytest.mark.parametrize("shape", list(QUOTED_DEEP))
def test_ups_big_quoted_pause_puts_nothing_back(rig, shape):
    sess = batched(rig, finished_block(X) + "\n" + QUOTED_DEEP[shape]())
    assert X not in sess.active_subagents


@pytest.mark.parametrize("shape", list(QUOTED_DEEP))
def test_ups_big_quoted_pause_lets_the_job_finish(rig, shape):
    sess = batched(rig, finished_block(X) + "\n" + QUOTED_DEEP[shape]())
    assert not sess.job_background_open()


@pytest.mark.parametrize("shape", ["open-results", "close-result-close-block",
                                   "batch-lookalike", "tag-soup", "deep-nesting",
                                   "alternating-x-blocks"])
def test_ups_big_pathological_prompt_is_handled_within_two_seconds(rig, shape):
    """The whole UserPromptSubmit handling (not just the parse) stays quick."""
    launched(rig, X)
    text = SHAPES[shape]()
    t0 = time.perf_counter()
    rig.hook("UserPromptSubmit", prompt=text)
    assert time.perf_counter() - t0 < 4 * BOUND


# Decision (2) at scale: a genuine pause after a huge result holding stray
# result tags may be lost. Outcome: job closes, no agent revived.
BIG_LOST = {
    "many-stray-closes-then-pause": lambda: (
        finished_block(Y, fill("a stray </result> tag ", 50_000)) + "\n" + pause_block(X)),
    "many-stray-opens-then-pause": lambda: (
        finished_block(Y, fill("it read <result> early ", 50_000)) + "\n" + pause_block(X)),
    "huge-unclosed-quote-then-pause": lambda: (
        quoting(Y, PROSE + finished_block(X, close_result=False).rsplit(
            "</task-notification>", 1)[0]) + "\n" + pause_block(X)),
    "close-tags-in-huge-prose-then-pause": lambda: (
        finished_block(Y, PROSE + "a stray </result> and </task-notification> in prose"
                       + PROSE) + "\n" + pause_block(X)),
}


@pytest.mark.parametrize("case", list(BIG_LOST))
def test_parser_big_lost_pause_names_no_one_but_x(case):
    assert set(agent_tree.still_running_task_ids(BIG_LOST[case]())) <= {X}


@pytest.mark.parametrize("case", list(BIG_LOST))
def test_parser_big_lost_pause_parses_under_half_a_second(case):
    assert best_time(agent_tree.still_running_task_ids, BIG_LOST[case]()) < BOUND


@pytest.mark.parametrize("case", list(BIG_LOST))
def test_ups_big_lost_pause_revives_no_finished_agent(rig, case):
    sess = batched(rig, BIG_LOST[case]())
    assert Y not in sess.active_subagents


@pytest.mark.parametrize("case", list(BIG_LOST))
def test_ups_big_lost_pause_ends_with_the_job_closed_after_x_reports(rig, case):
    sess = batched(rig, BIG_LOST[case]())
    rig.hook("SubagentStart", agent_id=X, agent_type=KIND)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=finished_block(X))
    stop(rig, "Shipped.", background_tasks=[])
    assert not sess.job_background_open()


@pytest.mark.parametrize("case", list(BIG_LOST))
def test_ups_big_lost_pause_leaves_no_agent_in_the_job(rig, case):
    sess = batched(rig, BIG_LOST[case]())
    rig.hook("SubagentStart", agent_id=X, agent_type=KIND)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=finished_block(X))
    stop(rig, "Shipped.", background_tasks=[])
    assert not ({X, Y} & set(sess.active_subagents))


def test_ups_live_sequence_with_huge_reports_keeps_the_job_then_finishes(rig):
    """spec.md's live sequence with huge reports: X pauses on its own
    shells, the parent Stop does not list it, X resumes and finishes; the
    final report's Stop is the job's Finished."""
    sess = launched(rig, X, Y)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("SubagentStop", agent_id=Y, agent_type=KIND)
    rig.hook("UserPromptSubmit",
             prompt=finished_block(Y, PROSE) + "\n" + x_pause_with("quoted-other-pauses"))
    stop(rig, "X still running.", background_tasks=[])
    kept = sess.job_background_open()
    rig.hook("SubagentStart", agent_id=X, agent_type=KIND)
    rig.hook("SubagentStop", agent_id=X, agent_type=KIND)
    rig.hook("UserPromptSubmit", prompt=quoting(X, PROSE + pause_block(X)))
    stop(rig, "Shipped.", background_tasks=[])
    assert (kept, sess.job_background_open()) == (True, False)


# ---- mid-turn queue-line path at scale ----------------------------------------------------------

def queue(r, content: str, operation: str) -> None:
    stamp = datetime.fromtimestamp(r.loop.wall(), timezone.utc).isoformat()
    entry = {"type": "queue-operation", "operation": operation,
             "content": content, "timestamp": stamp}
    if operation == "remove":
        entry["reason"] = "absorbed_mid_turn"
    h.append(r.transcript, entry)


def deliver(r, content):
    queue(r, content, "enqueue")
    r.sleep(10)
    queue(r, content, "remove")
    r.sleep(10)


@pytest.fixture
def busy(vloop, wire, mk_bot, dtach_side, tmp_path):  # noqa: F811
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_bytes(b"")
    bot = h.bb.make_wired_bot(mk_bot, wire)
    r = h.Rig(vloop, bot, wire, str(transcript))
    h.append(r.transcript, h.user_line())
    r.prompt("[via Telegram · @alice]\nship the settings fix")
    for a in (X, Y):
        r.agent_call(a, KIND)
    r.sleep(3)
    assert r.sess.status is Status.BUSY
    r.stop(X, KIND)
    r.stop(Y, KIND)
    return r


@pytest.mark.parametrize("case", list(BIG_KEPT_UPS))
def test_mid_turn_big_genuine_pause_keeps_the_agent_in_the_job(busy, case):
    deliver(busy, BIG_KEPT_UPS[case]())
    assert X in busy.sess.active_subagents


@pytest.mark.parametrize("shape", ["middle", "depth-200", "repeated-quoted-pauses"])
def test_mid_turn_big_quoted_pause_puts_nothing_back(busy, shape):
    deliver(busy, finished_block(X) + "\n" + QUOTED_DEEP[shape]())
    assert X not in busy.sess.active_subagents


@pytest.mark.parametrize("case", list(BIG_LOST))
def test_mid_turn_big_lost_pause_revives_no_one_else(busy, case):
    deliver(busy, BIG_LOST[case]())
    assert Y not in busy.sess.active_subagents


# ---- hook side: rights (decisions 1 and 2) ------------------------------------------------------

def _kit():
    name = "_peer_kit_pma"
    if name not in sys.modules:
        path = (Path(__file__).resolve().parent.parent / "peer-message-authority"
                / "_peer_kit.py")
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


kit = _kit()
R = kit.RECEIVER
LX, LY = "toolu_launchx5", "toolu_launchy5"
BASH = ("Bash", {"command": "make test"})


def _call():
    return {"subagent_type": KIND, "description": "Ship it", "prompt": "Ship it",
            "run_in_background": True}


def _answer(out: str):
    decision = None
    for line in out.strip().splitlines():
        hso = json.loads(line).get("hookSpecificOutput") or {}
        if hso.get("permissionDecision") == "deny":
            reason = hso.get("permissionDecisionReason", "")
            decision = "deny" if reason.startswith(enforce._BLOCK_MARKER) else "soft"
    return decision


def _tx(tmp_path, entries):
    return kit.write_transcript(tmp_path / "t.jsonl", entries)


def _base(t):
    return {"transcript_path": t, "cwd": kit.PROJECT, "session_id": "s1"}


def _tool_use(name="Bash"):
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t1", "name": name, "input": {}}]}}


def _said(text="ok"):
    return {"type": "assistant", "message": {"role": "assistant",
                                             "content": [{"type": "text", "text": text}]}}


def _pre(run_hook, t, tool_call=BASH):
    tool, inp = tool_call
    return _answer(run_hook({"hook_event_name": "PreToolUse", "tool_name": tool,
                             "tool_input": dict(inp), **_base(t)}))


def _ups(run_hook, t, prompt):
    run_hook({"hook_event_name": "UserPromptSubmit", "prompt": prompt, **_base(t)})


def _stop(run_hook, t):
    run_hook({"hook_event_name": "Stop", "stop_hook_active": False, **_base(t)})


def _launch(run_hook, t, agent, use):
    run_hook({"hook_event_name": "PreToolUse", "tool_name": "Agent",
              "tool_input": _call(), "tool_use_id": use, **_base(t)})
    run_hook({"hook_event_name": "PostToolUse", "tool_name": "Agent",
              "tool_input": _call(), "tool_use_id": use,
              "tool_response": {"isAsync": True, "status": "async_launched",
                                "agentId": agent}, **_base(t)})


@pytest.fixture
def _long_after(monkeypatch):
    monkeypatch.setattr(ps, "SELF_WAKE_SETTLE_SECONDS", 0.0, raising=False)
    monkeypatch.setattr(enforce, "_self_row_wait", lambda: None)


def _terminal_job(tmp_path, run_hook, entries=None, agent=X, use=LX):
    entries = list(entries or []) + [kit.human_entry("ship the settings fix")]
    _ups(run_hook, _tx(tmp_path, entries), "ship the settings fix")
    entries += [_tool_use("Agent")]
    _launch(run_hook, _tx(tmp_path, entries), agent, use)
    entries += [kit.tool_result("launched"), _said("started")]
    _stop(run_hook, _tx(tmp_path, entries))
    return entries


def _owner_job(tmp_path, run_hook, entries=None, agent=X, use=LX, msg=21):
    ps.write_note(R, kit.builtin_role("owner"), None, None, msg_id=msg, chat_id=1,
                  sender_key=(1, 1), author_user_id=1,
                  body="[via Telegram · @owner]\nship the settings fix",
                  raw_text="ship the settings fix")
    entries = list(entries or []) + [kit.telegram_entry("ship the settings fix")]
    _ups(run_hook, _tx(tmp_path, entries), "[via Telegram · @owner]\nship the settings fix")
    entries += [_tool_use("Agent")]
    _launch(run_hook, _tx(tmp_path, entries), agent, use)
    entries += [kit.tool_result("launched"), _said("started")]
    _stop(run_hook, _tx(tmp_path, entries))
    return entries


def _member_job(tmp_path, run_hook, entries=None, agent=X, use=LX, msg=22):
    ps.write_note(R, kit.builtin_role("user"), None, None, msg_id=msg, chat_id=1,
                  sender_key=(1, 7), author_user_id=7,
                  body="[via Telegram · @alice]\ntidy the logs", raw_text="tidy the logs",
                  scope_mode=True)
    entries = list(entries or []) + [kit.telegram_entry("tidy the logs", who="@alice")]
    _ups(run_hook, _tx(tmp_path, entries), "[via Telegram · @alice]\ntidy the logs")
    entries += [_tool_use("Agent")]
    _launch(run_hook, _tx(tmp_path, entries), agent, use)
    entries += [kit.tool_result("launched"), _said("started")]
    _stop(run_hook, _tx(tmp_path, entries))
    return entries


def _wake_row(text):
    return {"type": "user", "promptSource": "system", "turnOrigin": "task_notification",
            "origin": {"kind": "task-notification", "producer": "session-task",
                       "runId": "r5"},
            "message": {"role": "user", "content": text}}


def _with_launch_id(text: str, agent: str = X, use: str = LX) -> str:
    """*text* with *agent*'s tool-use-id in its LAST header of that agent."""
    head = f"<task-id>{agent}</task-id>\n"
    before, after = text.rsplit(head, 1)
    return before + head + f"<tool-use-id>{use}</tool-use-id>\n" + after


JOBS = {"terminal": _terminal_job, "owner": _owner_job}

# Small and big shapes of decision (2): the batched pause may be lost.
LOST = {
    "small-stray-close": lambda: (
        finished_block(Y, "the parser stopped at a stray </result> tag")
        + "\n" + pause_block(X)),
    "small-stray-open": lambda: (
        finished_block(Y, "it read the <result> tag too early") + "\n" + pause_block(X)),
    "small-unclosed-quote": lambda: (
        quoting(Y, finished_block(X, close_result=False).rsplit(
            "</task-notification>", 1)[0]) + "\n" + pause_block(X)),
    "small-middle-pause-before-stray-close": lambda: (
        pause_block(Y) + "\n" + pause_block(X) + "\n"
        + finished_block(Y, "a stray </result> in prose")),
    # MIDDLE_LOST and the padded-before shape with Y in Z's place (an
    # unlinked Z would bring in the fallback rights on its own)
    "small-middle-finished-pause-stray-close": lambda: (
        finished_block(Y) + "\n" + pause_block(X) + "\n"
        + finished_block(Y, "a stray </result> in prose")),
    "small-middle-finished-pause-stray-close-tags": lambda: (
        finished_block(Y) + "\n" + pause_block(X) + "\n"
        + finished_block(Y, "a stray </result> and </task-notification> in prose")),
    **{f"big-{k}": v for k, v in BIG_LOST.items()},
}


def _lost_batch_turn(tmp_path, run_hook, job, case):
    """X and Y launched in owner/terminal turns; one batch wake-up carries
    Y's report (stray tags) and X's first report (a pause, with its
    tool-use-id). Returns (entries, Bash decision in that turn)."""
    make = JOBS[job]
    extra = {"msg": 24} if job == "owner" else {}
    entries = make(tmp_path, run_hook, make(tmp_path, run_hook), agent=Y, use=LY, **extra)
    first = _with_launch_id(LOST[case]())
    _ups(run_hook, _tx(tmp_path, entries), first)
    entries += [_wake_row(first), _tool_use()]
    return entries, _pre(run_hook, _tx(tmp_path, entries))


def _late_final(tmp_path, run_hook, entries, final=None):
    entries += [kit.tool_result("ok"), _said("it waits")]
    _stop(run_hook, _tx(tmp_path, entries))
    final = final or finished_block(X)
    _ups(run_hook, _tx(tmp_path, entries), final)
    entries += [_wake_row(final), _tool_use()]
    return _pre(run_hook, _tx(tmp_path, entries))


@pytest.mark.usefixtures("_long_after")
@pytest.mark.parametrize("job", list(JOBS))
@pytest.mark.parametrize("case", list(LOST))
def test_hook_lost_batched_pause_turn_runs_bash(tmp_path, run_hook, job, case):
    _, decision = _lost_batch_turn(tmp_path, run_hook, job, case)
    assert decision is None


@pytest.mark.usefixtures("_long_after")
@pytest.mark.parametrize("job", list(JOBS))
@pytest.mark.parametrize("case", list(LOST))
def test_hook_lost_batched_pause_late_report_runs_bash(tmp_path, run_hook, job, case):
    entries, _ = _lost_batch_turn(tmp_path, run_hook, job, case)
    assert _late_final(tmp_path, run_hook, entries) is None


@pytest.mark.usefixtures("_long_after")
@pytest.mark.parametrize("job", list(JOBS))
@pytest.mark.parametrize("case", list(LOST))
def test_hook_lost_batched_pause_late_report_with_huge_result_runs_bash(
        tmp_path, run_hook, job, case):
    entries, _ = _lost_batch_turn(tmp_path, run_hook, job, case)
    assert _late_final(tmp_path, run_hook, entries,
                       finished_block(X, PROSE + "a stray </result> here")) is None


@pytest.mark.usefixtures("_long_after")
@pytest.mark.parametrize("job", list(JOBS))
@pytest.mark.parametrize("case", list(LOST))
def test_hook_lost_batched_pause_keeps_xs_launch_rights(tmp_path, run_hook, job, case):
    entries, _ = _lost_batch_turn(tmp_path, run_hook, job, case)
    _late_final(tmp_path, run_hook, entries)
    assert ps.launch_pin_for_agent(R, X)


@pytest.mark.usefixtures("_long_after")
@pytest.mark.parametrize("case", list(LOST))
def test_hook_lost_batched_pause_in_a_members_job_still_denies_bash(
        tmp_path, run_hook, case):
    """Fail-safe never widens: the member-launched agents' late report keeps
    the member's rules."""
    entries = _member_job(tmp_path, run_hook,
                          _member_job(tmp_path, run_hook), agent=Y, use=LY, msg=23)
    first = _with_launch_id(LOST[case]())
    _ups(run_hook, _tx(tmp_path, entries), first)
    entries += [_wake_row(first), _tool_use()]
    _pre(run_hook, _tx(tmp_path, entries))
    assert _late_final(tmp_path, run_hook, entries) == "deny"


@pytest.mark.usefixtures("_long_after")
@pytest.mark.parametrize("case", list(LOST))
def test_hook_lost_batched_pause_in_a_members_job_never_bypasses(
        tmp_path, run_hook, case):
    entries = _member_job(tmp_path, run_hook,
                          _member_job(tmp_path, run_hook), agent=Y, use=LY, msg=23)
    first = _with_launch_id(LOST[case]())
    _ups(run_hook, _tx(tmp_path, entries), first)
    entries += [_wake_row(first), _tool_use()]
    _pre(run_hook, _tx(tmp_path, entries))
    _late_final(tmp_path, run_hook, entries)
    assert ps.read_snapshot(R).get("bypass_safety") is not True


# Decision (1) through the hook: owner-launched X's report quoting
# member-launched Y's block gets the member's rules (strictest wins).
QUOTED_MEMBER = {
    "depth-1": lambda: quoting(X, finished_block(Y)),
    "depth-2": lambda: quoting(X, quoting(Z, finished_block(Y))),
    "unclosed": lambda: quoting(X, finished_block(Y).rsplit("</task-notification>", 1)[0]),
    "after-stray-close": lambda: quoting(
        X, "</result>\n</task-notification>\n" + finished_block(Y) + "\n<result>"),
    "deep-in-huge-result": lambda: quoting(X, PROSE + finished_block(Y) + PROSE),
    "at-end-of-huge-result": lambda: quoting(X, PROSE + quoting(Z, finished_block(Y))),
    "pause-quoted": lambda: quoting(X, pause_block(Y)),
}


def _owner_x_member_y_report(tmp_path, run_hook, text):
    """A member launches Y, then the owner launches X (the owner's turn is
    the latest, so the session's own rights are the owner's)."""
    entries = _member_job(tmp_path, run_hook, agent=Y, use=LY)
    entries = _owner_job(tmp_path, run_hook, entries, agent=X, use=LX)
    _ups(run_hook, _tx(tmp_path, entries), text)
    entries += [_wake_row(text), _tool_use()]
    return _pre(run_hook, _tx(tmp_path, entries))


@pytest.mark.usefixtures("_long_after")
@pytest.mark.parametrize("shape", list(QUOTED_MEMBER))
def test_hook_owner_report_quoting_a_member_block_gets_the_members_deny(
        tmp_path, run_hook, shape):
    assert _owner_x_member_y_report(tmp_path, run_hook, QUOTED_MEMBER[shape]()) == "deny"


@pytest.mark.usefixtures("_long_after")
def test_hook_owner_report_without_a_quote_runs_bash_in_the_same_setup(tmp_path, run_hook):
    """Control for the test above: the plain report keeps the owner's rights."""
    assert _owner_x_member_y_report(tmp_path, run_hook, finished_block(X, PROSE)) is None


@pytest.mark.usefixtures("_long_after")
@pytest.mark.parametrize("shape", list(QUOTED_MEMBER))
def test_hook_owner_report_quoting_a_member_block_never_bypasses(
        tmp_path, run_hook, shape):
    _owner_x_member_y_report(tmp_path, run_hook, QUOTED_MEMBER[shape]())
    assert ps.read_snapshot(R).get("bypass_safety") is not True


# Hook timing on huge wake-ups: the UserPromptSubmit hook reads every block.
HOOK_HUGE = {
    "many-quoted-linked-x": lambda: quoting(X, joined(lambda i: finished_block(X))),
    "many-unlinked-blocks": lambda: joined(lambda i: finished_block(other(i))),
    "tag-soup": lambda: finished_block(X, _soup()),
    "deep-nesting": lambda: quoting(X, _deep(500)),
    "open-results": lambda: finished_block(X, fill("<result>")),
}


@pytest.mark.usefixtures("_long_after")
@pytest.mark.parametrize("shape", list(HOOK_HUGE))
def test_hook_huge_wake_up_prompt_hook_runs_within_two_seconds(tmp_path, run_hook, shape):
    entries = _terminal_job(tmp_path, run_hook)
    t = _tx(tmp_path, entries)
    text = HOOK_HUGE[shape]()
    t0 = time.perf_counter()
    _ups(run_hook, t, text)
    assert time.perf_counter() - t0 < 4 * BOUND


@pytest.mark.usefixtures("_long_after")
@pytest.mark.parametrize("shape", ["many-quoted-linked-x", "open-results"])
def test_hook_huge_wake_up_of_the_terminals_own_agent_runs_bash(tmp_path, run_hook, shape):
    entries = _terminal_job(tmp_path, run_hook)
    text = HOOK_HUGE[shape]()
    _ups(run_hook, _tx(tmp_path, entries), text)
    entries += [_wake_row(text), _tool_use()]
    assert _pre(run_hook, _tx(tmp_path, entries)) is None


@pytest.mark.usefixtures("_long_after")
def test_hook_huge_wake_up_naming_only_strangers_denies_bash(tmp_path, run_hook):
    """Scale opens no path: unlinked agents' reports still get the floor."""
    entries = _terminal_job(tmp_path, run_hook)
    text = HOOK_HUGE["many-unlinked-blocks"]()
    _ups(run_hook, _tx(tmp_path, entries), text)
    entries += [_wake_row(text), _tool_use()]
    assert _pre(run_hook, _tx(tmp_path, entries)) == "deny"
