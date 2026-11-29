"""A member (a role without ``bypass_role_denies``) may type
``/effort <level>`` (one of Claude Code's levels, nothing after) like
``/model <x>``, but not the bare ``/effort`` (its interactive slider can
save defaults aipager never puts back), ``/effort ultracode ...`` or
anything after the level."""

from __future__ import annotations

import pytest

from aipager.policy import load_policy
from aipager.scope import Member, Scope

G = -1001
MEMBER, OWNER = 2, 1


@pytest.fixture
def bot(mk_bot):
    b = mk_bot(scopes=[Scope(chat_id=G, kind="group", label="team", members=(
        Member(id=OWNER, label="alice", role="owner"),
        Member(id=MEMBER, label="bob", role="user"),
    ))])
    b.policy = load_policy()
    return b


@pytest.mark.parametrize("text", ["/effort low", "/effort medium", "/effort high",
                                  "/effort xhigh", "/effort max", "/effort auto",
                                  " /effort low "])
def test_a_member_may_send_an_effort_level(bot, text):
    assert bot._command_needs_admin(text, MEMBER, chat_id=G) is False


@pytest.mark.parametrize("text", ["/effort", "/effort ultracode on", "/effort low x",
                                  "/effort LOW", "/effort lowx", "/efforts low"])
def test_a_member_may_not_send_other_effort_forms(bot, text):
    assert bot._command_needs_admin(text, MEMBER, chat_id=G) is True


def test_an_owner_may_send_any(bot):
    assert bot._command_needs_admin("/effort", OWNER, chat_id=G) is False
