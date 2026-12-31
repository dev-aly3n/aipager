"""In-progress wizard draft persistence (see :mod:`aipager.wizard`).

A multi-step sub-flow (building a group scope member-by-member) holds
its partial state in ``~/.config/aipager/.wizard-draft.json`` so a
crash or mid-flow cancel never strands the operator. Only *completed*
scopes are flushed to ``aipager.yaml``; the half-built one lives here
until confirmed. See architecture §3.0b (resilient wizard).
"""

from __future__ import annotations

import json
import logging

from aipager._test_guard import check_write
from aipager.private_file import write_private
from aipager.wizard._constants import CONFIG_DIR

log = logging.getLogger(__name__)

DRAFT_PATH = CONFIG_DIR / ".wizard-draft.json"


def save_draft(draft: dict) -> None:
    """Atomic-write the in-progress sub-flow state (mode 0600)."""
    write_private(DRAFT_PATH, json.dumps(draft))      # it can hold the bot token


def load_draft() -> dict | None:
    """Return the saved draft, or ``None`` if absent / unparseable."""
    if not DRAFT_PATH.exists():
        return None
    try:
        data = json.loads(DRAFT_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def clear_draft() -> None:
    """Delete the draft file (no-op if absent)."""
    check_write(DRAFT_PATH)
    try:
        DRAFT_PATH.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        log.debug("could not remove %s", DRAFT_PATH, exc_info=True)
