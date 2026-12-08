"""Helpers for tests of /usage now that its reply comes from a background
task (aipager.usage_refresh asks Claude Code for plan limits first)."""

from __future__ import annotations


async def usage_and_replies(handler, *args):
    """Run a /usage *handler* and wait for its reply in the same loop."""
    from aipager.bot import usage_cmd
    await handler(*args)
    await usage_cmd.drain_replies()
