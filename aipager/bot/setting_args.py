"""The words after ``/model`` and ``/effort``: a value, a session, or ``new``.

Both commands take ``[session] [value]`` in either order, the way
``/mode`` does (:func:`aipager.bot.mode_labels.parse_mode_args`), plus a
first word ``new`` for the chat's default for new sessions:

- a value word is the value, even when a live session has that name;
- with two value words, the one that names a live session is the session
  when only one of them does (``/effort high high`` reaches a session
  named ``high``; ``/effort low high`` with a session ``high`` sets low);
- any other word is the session's name;
- a word left over (a second name, a second value) is not ok: the caller
  shows the usage;
- ``new`` first (a reserved word, never a session name) selects the chat's
  new-session default; only a value may follow it.

Value words are never translated: Claude Code's level and model words.
"""

from __future__ import annotations

import re
from typing import Callable

#: The effort words ``/effort`` takes (Claude Code's levels, ``auto``) and
#: ``default`` for ``auto``.
EFFORT_WORDS = ("low", "medium", "high", "xhigh", "max", "auto")
_EFFORT_DEFAULT_WORD = "default"
#: The first word that selects the chat's default for new sessions.
NEW_SCOPE_WORD = "new"
#: ``/effort <level>`` exactly (fullmatch), one of the levels, nothing
#: after: the only form of Claude Code's ``/effort`` a member may send, and
#: the ``/<session> /effort <level>`` that goes through the switch's core.
EFFORT_SWITCH_RE = re.compile(r"/effort[\x20\t]+(low|medium|high|xhigh|max|auto)")


def effort_value(word: str) -> str | None:
    """The effort level *word* names (``default`` is ``auto``), or None."""
    w = word.strip().lower()
    if w == _EFFORT_DEFAULT_WORD:
        return "auto"
    return w if w in EFFORT_WORDS else None


def _model_choices():
    from aipager.config import MODEL_CHOICES  # local: config reads files at import
    return MODEL_CHOICES


def _alias(command: object) -> str:
    return str(command).split(None, 1)[-1].strip()


def model_label_for_word(word: str, choices=None) -> str | None:
    """The model picker label *word* names (the label itself without
    spaces, or the model it switches to, like ``opus`` or ``opus[1m]``),
    any case; None when it names none. What a chat's default stores."""
    w = word.strip().lower()
    if not w:
        return None
    for label, command in (choices if choices is not None else _model_choices()):
        if not isinstance(label, str):
            continue
        if label.strip().lower().replace(" ", "") == w or _alias(command).lower() == w:
            return label
    return None


def model_value(word: str, choices=None) -> str | None:
    """The model *word* switches a running session to: the picker's model
    for a label or alias, a retired row's model id, or a full ``claude-...``
    name as typed; None when it is not a model word."""
    from aipager.config import RETIRED_MODEL_LABELS  # local: config reads files at import

    w = word.strip()
    if not w:
        return None
    choices = choices if choices is not None else _model_choices()
    label = model_label_for_word(w, choices)
    if label is not None:
        for lbl, command in choices:
            if lbl == label:
                return _alias(command)
    low = w.lower()
    if low in {m.lower() for m in RETIRED_MODEL_LABELS.values()}:
        return low
    if low.startswith("claude-") and not w.startswith("-"):
        return w
    return None


def parse_setting_args(
    words, is_value: Callable[[str], object], session_exists: Callable[[str], bool],
) -> tuple[str | None, str | None, bool, bool]:
    """``(value_word, label, scope_new, ok)`` for the words after the command.

    *is_value*: whether a word is a value word (truthy). *session_exists*:
    whether a live session in the chat has exactly that name. The value is
    returned as typed (the caller maps it); ``label`` without a leading
    ``/``."""
    words = [w for w in words if w]
    if words and words[0].lower() == NEW_SCOPE_WORD:
        rest = words[1:]
        if len(rest) > 1 or (rest and not is_value(rest[0])):
            return None, None, True, False
        return (rest[0] if rest else None), None, True, True
    value = label = None
    for word in words:
        clean = word.lstrip("/")
        if value is None and is_value(clean):
            value = clean
        elif label is None:
            label = clean
        else:
            return value, label, False, False
    if value is not None and label is not None and is_value(label):
        # Two value words: the one naming a live session is the session,
        # when only one of them does.
        if session_exists(value) and not session_exists(label):
            value, label = label, value
    return value, label, False, True
