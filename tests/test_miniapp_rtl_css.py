"""The Mini App stylesheet reads right to left in Persian and is
unchanged left to right.

The page lays itself out with logical properties (``margin-inline-start``,
``padding-inline``, ``inset-inline-end``, ``text-align: start``...), so one
declaration serves both directions. ``tests/golden/miniapp_css_ltr.json``
is the stylesheet as it was before (recorded with
``AIPAGER_RECORD_CSS=1``), every rule resolved to physical longhands: the
current stylesheet, resolved for a left-to-right page, must equal it.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from aipager.miniapp.static._styles import CSS

GOLDEN = Path(__file__).parent / "golden" / "miniapp_css_ltr.json"


def _strip_comments(text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)


def rules(css: str = CSS) -> list[tuple[str, str, list[tuple[str, str]]]]:
    """``(context, selector, [(property, value)...])`` for every rule, in
    order; ``context`` names the enclosing at-rules (``@media ...``)."""
    out: list = []

    def walk(text: str, ctx: tuple) -> None:
        pos = 0
        while True:
            brace = text.find("{", pos)
            if brace < 0:
                return
            prelude = " ".join(text[pos:brace].split())
            depth, i = 1, brace + 1
            while depth:
                depth += {"{": 1, "}": -1}.get(text[i], 0)
                i += 1
            inner = text[brace + 1:i - 1]
            if "{" in inner:
                walk(inner, ctx + (prelude,))
            else:
                decls = []
                for part in inner.split(";"):
                    if ":" in part:
                        prop, _, value = part.partition(":")
                        decls.append((prop.strip(), " ".join(value.split())))
                out.append((" / ".join(ctx), prelude, decls))
            pos = i
    walk(_strip_comments(css), ())
    return out


def _values(value: str) -> list[str]:
    """Space-separated values, parentheses kept whole."""
    out, depth, cur = [], 0, ""
    for ch in value:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == " " and depth == 0:
            if cur:
                out.append(cur)
            cur = ""
        else:
            cur += ch
    if cur:
        out.append(cur)
    return out


def _box(prop: str, value: str) -> dict:
    v = _values(value)
    top, right, bottom, left = {1: (0, 0, 0, 0), 2: (0, 1, 0, 1), 3: (0, 1, 2, 1),
                                4: (0, 1, 2, 3)}[len(v)]
    return {f"{prop}-top": v[top], f"{prop}-right": v[right],
            f"{prop}-bottom": v[bottom], f"{prop}-left": v[left]}


_LTR = {
    "margin-inline-start": "margin-left", "margin-inline-end": "margin-right",
    "padding-inline-start": "padding-left", "padding-inline-end": "padding-right",
    "inset-inline-start": "left", "inset-inline-end": "right",
    "border-inline-start": "border-left", "border-inline-end": "border-right",
    "margin-block-start": "margin-top", "margin-block-end": "margin-bottom",
    "padding-block-start": "padding-top", "padding-block-end": "padding-bottom",
}


def resolve_ltr(decls) -> dict[str, str]:
    """The physical longhands a left-to-right page gets from *decls*."""
    out: dict[str, str] = {}
    for prop, value in decls:
        if prop in ("margin", "padding"):
            out.update(_box(prop, value))
        elif prop in ("margin-inline", "padding-inline", "margin-block", "padding-block"):
            base, axis = prop.split("-")
            v = _values(value)
            a, b = v[0], v[1] if len(v) > 1 else v[0]
            sides = ("left", "right") if axis == "inline" else ("top", "bottom")
            out[f"{base}-{sides[0]}"], out[f"{base}-{sides[1]}"] = a, b
        elif prop in _LTR:
            out[_LTR[prop]] = value
        elif prop == "text-align" and value in ("start", "end"):
            out[prop] = "left" if value == "start" else "right"
        else:
            out[prop] = value
    return out


def _rtl_only(selector: str) -> bool:
    return '[dir="rtl"]' in selector


def ltr_layout(css: str = CSS) -> list:
    """Every rule a left-to-right page applies, resolved to physical
    longhands."""
    return [[ctx, sel, sorted(resolve_ltr(decls).items())]
            for ctx, sel, decls in rules(css) if not _rtl_only(sel)]


def _as_json(layout) -> list:
    return [[ctx, sel, [list(p) for p in props]] for ctx, sel, props in layout]


#: The one rule that changed on purpose: the ring's "%" was CSS content
#: (``.lamp-num::after``); it is now a text span (``.lamp-pct``) the page
#: fills with its language's sign, drawn with the same style.
_PERCENT_BEFORE = [".lamp-num::after"]
_PERCENT_AFTER = ".lamp-pct"


#: The rules /settings → 🎨 Appearance added (2026-10-15), right after
#: the choice label's: the colour dot before a choice's label, one colour
#: per Telegram button style. (Its subheading went when Appearance became
#: a section of its own, below.)
_APPEARANCE_AFTER = ".choice.is-active .choice-main"
_APPEARANCE_ADDED = [
    ["", ".choice-main.swatch::before", [
        ["border-radius", "50%"], ["content", "\"\""], ["display", "inline-block"],
        ["height", "12px"], ["margin-right", "6px"], ["vertical-align", "-1px"],
        ["width", "12px"]]],
    ["", ".swatch-blue::before", [["background", "#3390ec"]]],
    ["", ".swatch-green::before", [["background", "#31b545"]]],
    ["", ".swatch-red::before", [["background", "#e53935"]]],
    ["", ".swatch-green-red::before", [
        ["background", "linear-gradient(90deg, #31b545 50%, #e53935 50%)"]]],
]


#: Appearance as a section of its own on the Settings tab (2026-10-15):
#: its groups sit under its heading the way the chat's preferences do,
#: right after their rule.
_APPEARANCE_SECTION_ADDED = {
    ("", "#settings-groups"): [
        ["", "#settings-appearance-groups", [["margin-top", "var(--s2)"]]],
    ],
}


#: The rules the quiet Updates card (2026-10-15) added: the card first on
#: the Settings tab, its head row (name, version, the small Check for
#: updates at the row's end, turning while it checks), no empty button row;
#: after ``.updates``, and its reduced-motion stop after the lantern's.
_UPDATES_CARD_ADDED = {
    ("", ".updates"): [
        ["", "#updates-block", [
            ["margin-bottom", "var(--s4)"], ["margin-top", "0"],
            ["padding-bottom", "var(--s3)"], ["padding-top", "var(--s3)"]]],
        ["", ".updates-head", [
            ["align-items", "center"], ["display", "flex"], ["gap", "var(--s3)"],
            ["min-height", "40px"]]],
        ["", ".updates-name", [
            ["align-items", "baseline"], ["display", "flex"], ["flex", "1 1 auto"],
            ["gap", "var(--s2)"], ["min-width", "0"]]],
        ["", ".updates-version", [
            ["color", "var(--ink-3)"], ["font-size", "13px"], ["line-height", "18px"]]],
        ["", ".updates-check", [
            ["align-items", "center"], ["border-radius", "var(--r-pill)"],
            ["color", "var(--accent)"], ["display", "inline-flex"], ["flex", "0 0 auto"],
            ["font-size", "var(--fs-sm)"], ["font-weight", "600"], ["gap", "6px"],
            ["margin-right", "calc(-1 * var(--s2))"], ["min-height", "40px"],
            ["padding-bottom", "0"], ["padding-left", "var(--s2)"],
            ["padding-right", "var(--s2)"], ["padding-top", "0"]]],
        ["", ".updates-check .ic", [["height", "18px"], ["width", "18px"]]],
        ["", ".updates-check:disabled", [["color", "var(--ink-3)"]]],
        ["", ".updates-check.is-checking .ic", [["animation", "spin 1.1s linear infinite"]]],
        ["", ".updates-actions:empty", [["display", "none"]]],
    ],
    ("@media (prefers-reduced-motion: reduce)", ".lamp-spin::before"): [
        ["@media (prefers-reduced-motion: reduce)", ".updates-check.is-checking .ic",
         [["animation", "none"]]],
    ],
}


#: A session waiting for its own background agents or shells (roadmap
#: 8.121, status ``tasks``) looks like a working one: each busy rule is
#: followed by its ``tasks`` twin (its state word wraps, _NARROW_ADDED).
_TASKS_ADDED = {
    ("", ".tile-busy"): [
        ["", ".tile-tasks", [
            ["background", "radial-gradient(130% 95% at 0% 0%, var(--lamp-work-soft) 0%, "
                           "transparent 62%), var(--surface)"],
            ["border-color", "color-mix(in srgb, var(--lamp-work) 32%, var(--line))"]]],
    ],
    ("", ".tile-busy .tile-state"): [
        ["", ".tile-tasks .tile-state", [
            ["background", "var(--lamp-work-soft)"], ["color", "var(--ink)"]]],
    ],
    ("", ".status-busy::before"): [
        ["", ".status-tasks", [["background", "var(--lamp-work-soft)"], ["color", "var(--ink)"]]],
        ["", ".status-tasks::before", [["background", "var(--lamp-work)"]]],
    ],
    ("", ".d-state-row .status-busy::before"): [
        ["", ".d-state-row .status-tasks::before", [
            ["background", "var(--lamp-work)"],
            ["box-shadow", "0 0 0 3px var(--lamp-work-soft)"]]],
    ],
}


#: The Usage page (roadmap 8.131): the window cards and bars (on a meter
#: track, amber near the limit), the Try again button under a failed load,
#: the 7-day chart and the token tables (one
#: column set, rows are subgrids); after ``.updates-again``.
_USAGE_ADDED = {
    ("", ".updates-again"): [
        ["", ".usage-card", [["background", "var(--surface)"], ["border", "1px solid var(--line)"], ["border-radius", "var(--r-card)"], ["margin-bottom", "var(--s3)"], ["margin-left", "0"], ["margin-right", "0"], ["margin-top", "0"], ["padding-bottom", "var(--s3)"], ["padding-left", "var(--s4)"], ["padding-right", "var(--s4)"], ["padding-top", "var(--s3)"]]],
        ["", ".usage-name", [["font-weight", "600"], ["margin-bottom", "var(--s2)"], ["margin-left", "0"], ["margin-right", "0"], ["margin-top", "0"]]],
        ["", ".usage-line", [["font-size", "var(--fs-sm)"], ["line-height", "var(--lh-sm)"], ["margin-bottom", "var(--s1)"], ["margin-left", "0"], ["margin-right", "0"], ["margin-top", "var(--s2)"]]],
        ["", ".usage-sub", [["color", "var(--ink-3)"], ["font-size", "13px"], ["line-height", "18px"], ["margin-bottom", "0"], ["margin-left", "0"], ["margin-right", "0"], ["margin-top", "var(--s1)"]]],
        ["", ".usage-retry", [["margin-top", "var(--s3)"]]],
        ["", ".ubar", [["background", "var(--meter-track)"], ["block-size", "8px"], ["border-radius", "var(--r-pill)"], ["overflow", "hidden"]]],
        ["", ".ubar-fill", [["background", "var(--accent)"], ["block-size", "100%"], ["border-radius", "var(--r-pill)"], ["inline-size", "calc(var(--pct, 0) * 1%)"]]],
        ["", ".ubar-fill.is-near", [["background", "var(--lamp-need)"]]],
        ["", ".utable", [["background", "var(--line)"], ["border", "1px solid var(--line)"], ["border-radius", "var(--r-card)"], ["display", "grid"], ["grid-template-columns", "minmax(min(7em, 22%), max-content) repeat(4, auto)"], ["overflow", "hidden"], ["row-gap", "1px"]]],
        ["", ".utable-row", [["background", "var(--surface)"], ["column-gap", "6px"], ["display", "grid"], ["font-size", "13px"], ["grid-column", "1 / -1"], ["grid-template-columns", "subgrid"], ["line-height", "18px"], ["padding-bottom", "var(--s2)"], ["padding-left", "var(--s3)"], ["padding-right", "var(--s3)"], ["padding-top", "var(--s2)"]]],
        ["", ".utable-head", [["align-items", "end"], ["color", "var(--ink-3)"], ["font-size", "12px"], ["font-weight", "600"], ["line-height", "15px"]]],
        ["", ".utable-head .utable-num", [["hyphens", "auto"], ["justify-self", "end"], ["max-inline-size", "100%"], ["overflow-wrap", "break-word"], ["width", "min-content"]]],
        ["", ".utable-label", [["min-width", "0"], ["overflow-wrap", "break-word"]]],
        ["", ".utable-num", [["font-variant-numeric", "tabular-nums"], ["text-align", "right"]]],
        ["", ".uchart", [["background", "var(--surface)"], ["border", "1px solid var(--line)"], ["border-radius", "var(--r-card)"], ["margin-bottom", "var(--s2)"], ["margin-left", "0"], ["margin-right", "0"], ["margin-top", "0"], ["padding-bottom", "var(--s2)"], ["padding-left", "var(--s3)"], ["padding-right", "var(--s3)"], ["padding-top", "var(--s3)"]]],
        ["", ".uchart-plot", [["align-items", "flex-end"], ["border-bottom", "1px solid var(--chart-base)"], ["display", "flex"], ["gap", "2px"]]],
        ["", ".uchart-col", [["align-items", "center"], ["display", "flex"], ["flex", "1 1 0"], ["flex-direction", "column"], ["justify-content", "flex-end"], ["min-width", "0"]]],
        ["", ".uchart-val", [["color", "var(--ink-2)"], ["font-size", "11px"], ["font-variant-numeric", "tabular-nums"], ["line-height", "14px"], ["margin-bottom", "4px"], ["white-space", "nowrap"]]],
        ["", ".uchart-bar", [["background", "var(--chart-rest)"], ["border-radius", "4px 4px 0 0"], ["inline-size", "min(24px, 72%)"]]],
        ["", ".uchart-bar.is-zero", [["background", "var(--chart-base)"]]],
        ["", ".is-today > .uchart-bar", [["background", "var(--accent)"]]],
        ["", ".is-today > .uchart-val", [["color", "var(--ink)"], ["font-weight", "600"]]],
        ["", ".uchart-days", [["display", "flex"], ["gap", "2px"], ["margin-top", "6px"]]],
        ["", ".uchart-day", [["color", "var(--ink-3)"], ["flex", "1 1 0"], ["font-size", "11px"], ["line-height", "14px"], ["min-width", "0"], ["overflow", "hidden"], ["text-align", "center"], ["white-space", "nowrap"]]],
        ["", ".uchart-day.is-today", [["color", "var(--ink)"], ["font-weight", "600"]]],
        ["", ".uchart-note", [["margin-bottom", "var(--s3)"]]],
    ],
}

#: Custom properties the Usage page added to ``:root`` (and the no
#: color-mix fallback): the meter track and the chart's two tones.
_ROOT_ADDED = {
    "": [["--chart-base", "color-mix(in srgb, var(--ink) 35%, var(--surface))"],
         ["--chart-rest", "color-mix(in srgb, var(--accent) 42%, var(--surface))"],
         ["--meter-track", "color-mix(in srgb, var(--ink) 16%, var(--surface))"],
         # The warning callout's tokens (model and effort, 2026-11-28): the
         # amber pair, so they follow the light and dark schemes.
         ["--warn-ink", "var(--need-ink)"], ["--warn-line", "var(--lamp-need)"],
         ["--warn-soft", "var(--need-soft)"]],
    "@supports not (color: color-mix(in srgb, red 50%, blue))": [
        ["--chart-base", "var(--ink)"],
        ["--chart-rest", "var(--tg-theme-hint-color, #999999)"],
        ["--meter-track", "var(--tg-theme-section-separator-color, #d9d9d9)"]],
}


#: The Usage tab (roadmap 8.131): three tabs, always, fit 320px in every
#: language (a long label may break); after the tab's own rule.
_USAGE_TAB_ADDED = {
    ("", ".tabbar-btn"): [
        ["", ".tabbar-btn", [["min-width", "0"], ["padding-bottom", "0"], ["padding-left", "2px"],
                             ["padding-right", "2px"], ["padding-top", "0"]]],
        ["", ".tabbar-label", [["hyphens", "auto"], ["line-height", "18px"], ["min-width", "0"],
                               ["overflow-wrap", "anywhere"], ["text-align", "center"]]],
    ],
}

#: Model and effort (2026-11-28, reworked 2026-11-29): Effort is the
#: Model dropdown (no rules of its own); the warning callout and the
#: running-sessions report are drawn inside the confirm dialog (its
#: ``.modal-extra`` reads from the start edge); after the connection
#: badge's rules.
_EFFORT_ADDED = {
    ("", ".conn-offline"): [
        ["", ".callout-warning", [["background", "var(--warn-soft)"], ["border", "1px solid var(--warn-line)"], ["border-inline-start-width", "4px"], ["border-radius", "var(--r-card)"], ["color", "var(--ink)"], ["margin-bottom", "var(--s3)"], ["margin-left", "0"], ["margin-right", "0"], ["margin-top", "var(--s3)"], ["overflow-wrap", "anywhere"], ["padding-bottom", "var(--s3)"], ["padding-left", "var(--s4)"], ["padding-right", "var(--s4)"], ["padding-top", "var(--s3)"]]],
        ["", ".callout-warning p", [["margin-bottom", "var(--s2)"], ["margin-left", "0"], ["margin-right", "0"], ["margin-top", "0"]]],
        ["", ".callout-title", [["color", "var(--warn-ink)"], ["font-weight", "700"]]],
        ["", ".modal-extra", [["margin-bottom", "var(--s4)"], ["margin-left", "0"], ["margin-right", "0"], ["margin-top", "0"], ["overflow-wrap", "anywhere"], ["text-align", "left"]]],
        ["", ".modal-extra .callout-warning", [["margin-bottom", "0"], ["margin-left", "0"], ["margin-right", "0"], ["margin-top", "0"]]],
        ["", ".modal-extra .callout-warning p:last-child", [["margin-bottom", "0"]]],
        ["", ".ns-report", [["max-height", "50vh"], ["overflow-y", "auto"]]],
        ["", ".ns-lines", [["list-style", "none"], ["margin-bottom", "var(--s2)"], ["margin-left", "0"], ["margin-right", "0"], ["margin-top", "0"], ["padding-bottom", "0"], ["padding-left", "0"], ["padding-right", "0"], ["padding-top", "0"]]],
        ["", ".ns-lines li", [["display", "flex"], ["flex-wrap", "wrap"], ["gap", "var(--s2)"], ["padding-bottom", "2px"], ["padding-left", "0"], ["padding-right", "0"], ["padding-top", "2px"]]],
        ["", ".ns-name", [["font-weight", "600"]]],
    ],
    # Long answers (the running-sessions question and its warning) one per
    # row, the main one on top.
    ("", ".modal-actions"): [
        ["", ".modal-actions.is-stacked", [["flex-direction", "column-reverse"]]],
        ["", ".modal-actions.is-stacked .modal-btn", [["flex", "0 0 auto"], ["padding-bottom", "var(--s2)"], ["padding-left", "var(--s3)"], ["padding-right", "var(--s3)"], ["padding-top", "var(--s2)"]]],
    ],
}

#: Rules whose selector grew (the session page's Effort sits under its
#: Model with the same gap).
_SELECTOR_GREW = {"#detail-model": "#detail-model, #detail-effort"}

#: Narrow phones (320px) in every language: a tile's state word and age
#: drop below the ring and may wrap between words (the tile grows; a
#: little less padding under 360px), "no folder" wraps, and a beacon's age
#: drops to its own line before the name is cut. A tab's count goes under
#: its label rather than break the word.
_NARROW_ADDED = {
    ("", ".tabbar-btn"): [
        ["", ".tabbar-btn", [["column-gap", "var(--s2)"], ["flex-wrap", "wrap"],
                             ["row-gap", "0"]]],
    ],
    ("", ".beacon-age"): [
        ["", ".beacon-top", [["flex-wrap", "wrap"], ["row-gap", "2px"]]],
    ],
    ("", ".tile-age"): [
        ["", ".tile", [["height", "auto"], ["min-height", "132px"]]],
        ["", ".tile-top", [["flex-wrap", "wrap"]]],
        ["", ".tile-side", [["flex", "1 1 auto"]]],
        ["", ".tile-state, .tile-age", [["max-width", "100%"], ["overflow-wrap", "break-word"],
                                        ["text-align", "right"], ["white-space", "normal"]]],
        ["", ".tile-state", [["border-radius", "var(--r-chip)"]]],
        ["", ".tile-project.tile-none", [["overflow-wrap", "break-word"],
                                         ["white-space", "normal"]]],
        ["", ":root:lang(ko) .tile-state, :root:lang(ko) .tile-age",
         [["word-break", "keep-all"]]],
        ["@media (max-width: 359px)", ".tile", [["padding-left", "12px"],
                                                ["padding-right", "12px"]]],
        ["@media (max-width: 359px)", ".tile-state", [["padding-left", "6px"],
                                                      ["padding-right", "6px"]]],
    ],
}

#: The session page's Settings card (2026-12-07): the header's lamp and
#: inline rename, the Settings and Info cards, the effort stops, the mode
#: control and the model sheet; the state row's dot, the Model/Effort
#: hosts' gap and the rename dialog's field went.
_SESSION_PAGE_ADDED = {
    ("", ":root:lang(ko) .tile-state, :root:lang(ko) .tile-age"): [
        ["", ":root:lang(ko) #view-detail", [["word-break", "keep-all"]]],
    ],
    ("", ".d-state-row .status::before"): [
        ["", ".d-head .lamp-sm", [["--ring", "10px"], ["height", "20px"], ["margin-top", "3px"], ["width", "20px"]]],
        ["", ".d-edit", [["border-radius", "var(--r-ctl)"], ["color", "var(--accent)"], ["display", "grid"], ["flex", "0 0 auto"], ["margin-bottom", "-8px"], ["margin-top", "-8px"], ["min-height", "44px"], ["min-width", "44px"], ["place-items", "center"]]],
        ["", ".d-edit .ic", [["background", "var(--lamp-work-soft)"], ["border-radius", "10px"], ["height", "32px"], ["padding-bottom", "7px"], ["padding-left", "7px"], ["padding-right", "7px"], ["padding-top", "7px"], ["width", "32px"]]],
        ["", ".d-edit-ok .ic", [["background", "var(--accent)"], ["color", "var(--on-accent)"]]],
        ["", ".d-edit:disabled", [["opacity", "0.45"]]],
        ["", ".d-rename", [["align-items", "center"], ["display", "flex"], ["flex", "1 1 auto"], ["gap", "var(--s1)"], ["min-width", "0"]]],
        ["", ".d-rename .field-input", [["flex", "1 1 auto"], ["font-weight", "600"], ["min-height", "44px"], ["min-width", "0"]]],
    ],
    ("", ".fact-mono dd"): [
        ["", ".info-card .facts", [["margin-top", "0"]]],
        ["", ".fact-meter", [["block-size", "4px"], ["margin-top", "6px"]]],
        ["", ".set-card", [["background", "var(--surface)"], ["border", "1px solid var(--line)"], ["border-radius", "var(--r-card)"], ["overflow", "hidden"]]],
        ["", ".set-row", [["align-items", "center"], ["display", "flex"], ["gap", "var(--s3)"], ["min-height", "56px"], ["padding-bottom", "var(--s2)"], ["padding-left", "var(--s4)"], ["padding-right", "var(--s4)"], ["padding-top", "var(--s2)"], ["text-align", "left"], ["width", "100%"]]],
        ["", ".set-ic", [["background", "var(--lamp-work-soft)"], ["border-radius", "10px"], ["color", "var(--accent)"], ["display", "grid"], ["flex", "0 0 auto"], ["height", "32px"], ["place-items", "center"], ["width", "32px"]]],
        ["", ".set-ic .ic", [["height", "18px"], ["width", "18px"]]],
        ["", "#detail-settings:not([data-state=\"on\"]) .set-ic", [["background", "var(--fill)"], ["color", "var(--ink-3)"]]],
        ["", ".set-label", [["flex", "0 0 auto"], ["font-weight", "500"], ["max-inline-size", "50%"], ["overflow-wrap", "anywhere"]]],
        ["", ".set-head .set-label:last-child", [["flex", "1 1 auto"], ["max-inline-size", "none"]]],
        ["", ".set-value", [["color", "var(--accent)"], ["flex", "1 1 auto"], ["font-weight", "600"], ["min-width", "0"], ["overflow", "hidden"], ["text-align", "right"], ["text-overflow", "ellipsis"], ["white-space", "nowrap"]]],
        ["", ".set-value.is-off", [["color", "var(--ink-2)"]]],
        ["", ".set-row:disabled .chev", [["display", "none"]]],
        ["", ".set-card > .ctl-note", [["margin-bottom", "0"], ["margin-left", "0"], ["margin-right", "0"], ["margin-top", "0"], ["padding-bottom", "var(--s3)"], ["padding-left", "var(--s4)"], ["padding-right", "var(--s4)"], ["padding-top", "0"]]],
        ["", ".set-block", [["border-top", "1px solid var(--line)"], ["padding-bottom", "var(--s4)"], ["padding-left", "var(--s4)"], ["padding-right", "var(--s4)"], ["padding-top", "var(--s3)"]]],
        ["", ".set-head", [["align-items", "center"], ["display", "flex"], ["gap", "var(--s3)"], ["min-height", "32px"]]],
        ["", ".ctl-note", [["color", "var(--ink-3)"], ["font-size", "13px"], ["line-height", "18px"], ["margin-bottom", "0"], ["margin-left", "0"], ["margin-right", "0"], ["margin-top", "var(--s2)"]]],
        ["", ".effort-steps", [["display", "flex"], ["margin-top", "var(--s2)"], ["position", "relative"]]],
        ["", ".effort-steps::before, .effort-steps::after", [["block-size", "4px"], ["border-radius", "2px"], ["content", "\"\""], ["left", "calc(100% / 12)"], ["margin-top", "-2px"], ["position", "absolute"], ["top", "50%"]]],
        ["", ".effort-steps::before", [["background", "var(--meter-track)"], ["right", "calc(100% / 12)"]]],
        ["", ".effort-steps::after", [["background", "var(--accent)"], ["inline-size", "calc((100% - 100% / 6) * var(--at, 0) / 5)"]]],
        ["", ".effort-stop", [["border-radius", "var(--r-chip)"], ["display", "grid"], ["flex", "1 1 0"], ["min-height", "44px"], ["min-width", "0"], ["place-items", "center"], ["position", "relative"], ["z-index", "1"]]],
        ["", ".effort-dot", [["background", "var(--meter-track)"], ["border-radius", "50%"], ["height", "12px"], ["width", "12px"]]],
        ["", ".effort-stop.is-fill .effort-dot", [["background", "var(--accent)"]]],
        ["", ".effort-stop[aria-checked=\"true\"] .effort-dot", [["background", "var(--on-accent)"], ["border", "4px solid var(--accent)"], ["height", "22px"], ["width", "22px"]]],
        ["", ".effort-steps:not([data-state=\"on\"])::after, .effort-steps:not([data-state=\"on\"]) .is-fill .effort-dot", [["background", "var(--ink-3)"]]],
        ["", ".effort-steps:not([data-state=\"on\"]) [aria-checked=\"true\"] .effort-dot", [["background", "var(--surface)"], ["border-color", "var(--ink-3)"]]],
        ["", ".effort-caps", [["color", "var(--ink-3)"], ["display", "flex"], ["font-size", "var(--fs-cap)"], ["gap", "var(--s2)"], ["justify-content", "space-between"], ["line-height", "var(--lh-cap)"]]],
        ["", ".mode-seg", [["background", "var(--fill)"], ["border-radius", "var(--r-ctl)"], ["display", "flex"], ["flex-wrap", "wrap"], ["gap", "2px"], ["margin-top", "var(--s3)"], ["padding-bottom", "3px"], ["padding-left", "3px"], ["padding-right", "3px"], ["padding-top", "3px"]]],
        ["", ".mode-seg-btn", [["align-items", "center"], ["border", "1px solid transparent"], ["border-radius", "11px"], ["color", "var(--accent)"], ["display", "flex"], ["flex", "1 1 auto"], ["font-size", "13px"], ["font-weight", "600"], ["gap", "4px"], ["justify-content", "center"], ["line-height", "17px"], ["min-height", "44px"], ["min-width", "min-content"], ["padding-bottom", "2px"], ["padding-left", "4px"], ["padding-right", "4px"], ["padding-top", "2px"], ["text-align", "center"]]],
        ["", ".mode-seg-btn .ic", [["height", "14px"], ["width", "14px"]]],
        ["", ".mode-word", [["min-width", "0"]]],
        ["", ".mode-seg-btn[aria-checked=\"true\"]", [["background", "var(--surface)"], ["border-color", "var(--line)"], ["color", "var(--ink)"]]],
        ["", ".mode-seg-btn.mode-full[aria-checked=\"true\"]", [["background", "var(--warn-soft)"], ["border-color", "var(--warn-line)"], ["color", "var(--warn-ink)"]]],
        ["", ".mode-seg-btn:disabled", [["opacity", "0.45"]]],
        ["", ".mode-seg:not([data-state=\"on\"]) .mode-seg-btn", [["color", "var(--ink-2)"]]],
        ["", ".mode-seg .mode-seg-btn[aria-checked=\"true\"]:disabled", [["opacity", "1"]]],
        ["", ".mode-help", [["color", "var(--ink-2)"], ["font-size", "13px"], ["line-height", "18px"], ["margin-bottom", "0"], ["margin-left", "0"], ["margin-right", "0"], ["margin-top", "var(--s2)"]]],
        ["", ".mode-help.is-warn", [["color", "var(--warn-ink)"]]],
    ],
    ("", ".modal-body"): [
        ["", ".overlay.is-sheet", [["align-items", "flex-end"], ["padding-bottom", "0"], ["padding-left", "0"], ["padding-right", "0"]]],
        ["", ".modal.is-sheet", [["animation", "sheet-up var(--t-enter) var(--ease)"], ["border-end-end-radius", "0"], ["border-end-start-radius", "0"], ["max-height", "calc(100vh - var(--s6))"], ["max-width", "560px"], ["overflow-y", "auto"], ["padding-bottom", "calc(var(--s4) + var(--safe-bottom))"], ["text-align", "left"]]],
        ["", ".sheet-list", [["display", "flex"], ["flex-direction", "column"], ["gap", "var(--s2)"], ["margin-bottom", "var(--s3)"]]],
        ["", ".sheet-choice", [["background", "var(--fill)"], ["border-radius", "var(--r-ctl)"], ["display", "flex"], ["flex-direction", "column"], ["justify-content", "center"], ["min-height", "56px"], ["padding-bottom", "var(--s2)"], ["padding-left", "var(--s4)"], ["padding-right", "var(--s4)"], ["padding-top", "var(--s2)"], ["text-align", "left"], ["width", "100%"]]],
        ["", ".sheet-name", [["color", "var(--accent)"], ["font-weight", "600"]]],
        ["", ".sheet-hint", [["color", "var(--ink-3)"], ["font-size", "13px"], ["line-height", "18px"], ["overflow-wrap", "anywhere"]]],
    ],
    ("@keyframes sheet-in", "from"): [
        ["@keyframes sheet-up", "from", [["transform", "translateY(100%)"]]],
    ],
    ("@media (hover: hover)", ".tile:hover, .shelf-row:hover, .chip:hover"): [
        ["@media (hover: hover)", ".menu-item:hover, .grp-head:hover, .choice:hover, .sect-toggle:hover, .set-row:not(:disabled):hover", [["background", "var(--fill)"]]],
    ],
}
_SESSION_PAGE_GONE = {
    ("", ".d-state-row .status-busy::before"),
    ("", ".d-state-row .status-tasks::before"),
    ("", ".d-state-row .status-waiting::before"),
    ("", ".d-state-row .status-gone::before"),
    ("", "#detail-model, #detail-effort"),
    ("", "#confirm-rename-input"),
    ("", "#confirm-rename-error"),
    ("@media (hover: hover)", ".menu-item:hover, .grp-head:hover, .choice:hover, .sect-toggle:hover"),
}
_SESSION_PAGE_CHANGED = {
    ("", ".d-state-row .status::before"): [["display", "none"]],
}
#: The model sheet rises with its own animation, so reduced motion stops
#: it by name (a `.modal` reset loses to the more specific `.modal.is-sheet`).
_SESSION_PAGE_RENAMED = {
    ("@media (prefers-reduced-motion: reduce)",
     "section:not([hidden]), .is-new, .menu, .modal, .overlay, .grp-body"):
        "section:not([hidden]), .is-new, .menu, .modal, .modal.is-sheet, .overlay, .grp-body",
}


# The per-script fonts: the @font-face rules first (one per bundled file,
# checked in tests/test_miniapp_fonts.py), and each script's font stack
# after the light scheme rule. Fonts only; no layout changes.
_SYS = '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif'
_FONTS_ADDED = {
    ("", 'html[data-scheme="light"]'): [
        ["", ":root:lang(fa)", [["--font", '"Vazirmatn", ' + _SYS],
                                ["--mono", 'ui-monospace, SFMono-Regular, Menlo, "Vazirmatn", monospace']]],
        ["", ":root:lang(ar)", [["--font", '"Noto Sans Arabic", ' + _SYS],
                                ["--mono", 'ui-monospace, SFMono-Regular, Menlo, "Noto Sans Arabic", '
                                           'monospace']]],
        ["", ":root:lang(vi)", [["--font", '"Be Vietnam Pro", ' + _SYS]]],
        ["", ":root:lang(ko)", [["--font", '"Apple SD Gothic Neo", "Noto Sans KR", "Malgun Gothic", '
                                           + _SYS]]],
        ["", ":root:lang(zh)", [["--font", '"PingFang SC", "Noto Sans SC", "Microsoft YaHei", '
                                           + _SYS]]],
    ],
}


# The Mini App's Artifacts section, page and share page (aipager.artifacts):
# their rules, read from the stylesheet as it is now, after their anchors.
_ARTIFACTS_ADDED = {
    ('', '.updates-again'): [
        ["", ".art-wrap", [["margin-top", "0"]]],
        ["", ".art-head", [["align-items", "center"], ["display", "flex"], ["gap", "var(--s2)"]]],
        ["", ".art-head .sect-title", [["flex", "1 1 auto"], ["margin-bottom", "0"], ["margin-left", "var(--s1)"], ["margin-right", "var(--s1)"], ["margin-top", "0"]]],
        ["", ".art-heading .ic", [["height", "16px"], ["width", "16px"]]],
        ["", ".art-share-btn", [["border-radius", "var(--r-pill)"], ["flex", "0 0 auto"], ["font-size", "var(--fs-sm)"], ["gap", "6px"], ["min-height", "36px"], ["padding-bottom", "0"], ["padding-left", "var(--s4)"], ["padding-right", "var(--s4)"], ["padding-top", "0"]]],
        ["", ".art-share-btn .ic", [["height", "18px"], ["width", "18px"]]],
        ["", ".art-grid", [["margin-top", "var(--s3)"], ["position", "relative"]]],
        ["", ".art-vrow", [["display", "grid"], ["gap", "var(--s3)"], ["inset-inline", "0"], ["position", "absolute"]]],
        ["", ".art-card", [["background", "var(--surface)"], ["border", "1px solid var(--line)"], ["border-radius", "var(--r-ctl)"], ["color", "var(--ink)"], ["display", "flex"], ["flex-direction", "column"], ["min-width", "0"], ["overflow", "hidden"], ["padding-bottom", "0"], ["padding-left", "0"], ["padding-right", "0"], ["padding-top", "0"], ["text-align", "left"], ["transition", "transform var(--t-base) var(--ease)"]]],
        ["", ".art-card:active", [["transform", "scale(0.98)"]]],
        ["", ".art-cell", [["display", "flex"], ["min-width", "0"], ["position", "relative"]]],
        ["", ".art-cell > .art-card", [["flex", "1 1 auto"]]],
        ["", ".art-more", [["color", "var(--ink-2)"], ["display", "grid"], ["height", "44px"], ["place-items", "center"], ["position", "absolute"], ["right", "0"], ["top", "0"], ["width", "44px"]]],
        ["", ".art-more::before", [["background", "var(--surface)"], ["border-radius", "50%"], ["box-shadow", "0 1px 3px rgba(0, 0, 0, 0.14)"], ["content", "\"\""], ["inset", "8px"], ["position", "absolute"]]],
        ["", ".art-more .ic", [["height", "18px"], ["position", "relative"], ["width", "18px"]]],
        ["", ".art-more:active::before", [["background", "var(--fill)"]]],
        ["", ".art-cell.has-more .art-out", [["left", "var(--s2)"], ["right", "auto"]]],
        ["", ".art-more-bar", [["flex", "0 0 auto"], ["min-height", "36px"], ["width", "36px"]]],
        ["", ".sheet-choice.art-act", [["align-items", "center"], ["flex-direction", "row"], ["gap", "var(--s3)"], ["justify-content", "flex-start"]]],
        ["", ".art-act > .ic", [["color", "var(--accent)"], ["height", "20px"], ["width", "20px"]]],
        ["", ".art-act-text", [["display", "flex"], ["flex-direction", "column"], ["min-width", "0"]]],
        ["", ".art-act.is-danger .sheet-name, .art-act.is-danger > .ic", [["color", "var(--danger-ink)"]]],
        ["", ".sheet-choice.art-act.is-danger", [["background", "var(--danger-soft)"]]],
        ["", ".art-thumb", [["align-items", "center"], ["aspect-ratio", "16 / 10"], ["background", "var(--fill)"], ["color", "var(--k)"], ["display", "flex"], ["justify-content", "center"], ["min-height", "84px"], ["position", "relative"]]],
        ["", ".art-thumb .art-kind", [["height", "34px"], ["width", "34px"]]],
        ["", ".art-k-page", [["--k", "var(--accent)"]]],
        ["", ".art-k-deck", [["--k", "var(--lamp-need)"]]],
        ["", ".art-k-doc", [["--k", "#3b6fd9"]]],
        ["", ".art-k-sheet", [["--k", "#1f9d55"]]],
        ["", ".art-k-design", [["--k", "#8b5cf6"]]],
        ["", ".art-k-typed", [["--k", "var(--ink-3)"]]],
        ["", "html[data-scheme=\"dark\"] .art-k-doc", [["--k", "#7fa3f5"]]],
        ["", "html[data-scheme=\"dark\"] .art-k-sheet", [["--k", "#4cc488"]]],
        ["", "html[data-scheme=\"dark\"] .art-k-design", [["--k", "#b39dff"]]],
        ["@supports (color: color-mix(in srgb, red 50%, blue))", ".art-thumb", [["background", "color-mix(in srgb, var(--k) 13%, var(--surface))"]]],
        ["", ".art-out", [["align-items", "center"], ["background", "var(--surface)"], ["border-radius", "50%"], ["box-shadow", "0 1px 3px rgba(0, 0, 0, 0.14)"], ["color", "var(--ink-2)"], ["display", "flex"], ["height", "26px"], ["justify-content", "center"], ["position", "absolute"], ["right", "var(--s2)"], ["top", "var(--s2)"], ["width", "26px"]]],
        ["", ".art-out .ic", [["height", "15px"], ["width", "15px"]]],
        ["", ".art-text", [["display", "flex"], ["flex-direction", "column"], ["gap", "2px"], ["min-width", "0"], ["padding-bottom", "var(--s3)"], ["padding-left", "var(--s3)"], ["padding-right", "var(--s3)"], ["padding-top", "var(--s2)"]]],
        ["", ".art-name", [["-webkit-box-orient", "vertical"], ["-webkit-line-clamp", "2"], ["display", "-webkit-box"], ["font-size", "14px"], ["font-weight", "600"], ["line-height", "19px"], ["overflow", "hidden"], ["overflow-wrap", "anywhere"]]],
        ["", ".art-meta", [["color", "var(--ink-3)"], ["font-size", "var(--fs-cap)"], ["line-height", "var(--lh-cap)"], ["overflow-wrap", "anywhere"]]],
        ["", ".art-where", [["color", "var(--ink-2)"]]],
        ["", ".art-bar", [["align-items", "center"], ["display", "flex"], ["gap", "var(--s2)"], ["margin-bottom", "var(--s2)"]]],
        ["", ".art-title", [["flex", "1 1 auto"], ["font-size", "15px"], ["font-weight", "700"], ["line-height", "20px"], ["margin-bottom", "0"], ["margin-left", "0"], ["margin-right", "0"], ["margin-top", "0"], ["min-width", "0"], ["overflow", "hidden"], ["text-overflow", "ellipsis"], ["white-space", "nowrap"]]],
        ["", ".art-site", [["flex", "0 0 auto"], ["font-size", "var(--fs-cap)"], ["min-height", "32px"], ["padding-bottom", "0"], ["padding-left", "var(--s3)"], ["padding-right", "var(--s3)"], ["padding-top", "0"]]],
        ["", ".art-partial", [["font-size", "var(--fs-cap)"], ["line-height", "var(--lh-cap)"], ["margin-bottom", "var(--s2)"], ["margin-left", "var(--s1)"], ["margin-right", "var(--s1)"], ["margin-top", "0"]]],
        ["", ".art-stage", [["background", "var(--surface)"], ["border", "1px solid var(--line)"], ["border-radius", "var(--r-card)"], ["height", "calc(var(--tg-viewport-stable-height, 100vh) - 132px)"], ["min-height", "320px"], ["overflow", "hidden"], ["position", "relative"]]],
        ["", "html.is-art .app-head", [["display", "none"]]],
        ["", "html.is-art #view-artifact:not([hidden])", [["background", "var(--canvas)"], ["display", "flex"], ["flex-direction", "column"], ["inset", "0"], ["padding-bottom", "calc(var(--s2) + var(--safe-bottom))"], ["padding-left", "max(var(--s2), env(safe-area-inset-left, 0px), env(safe-area-inset-right, 0px))"], ["padding-right", "max(var(--s2), env(safe-area-inset-left, 0px), env(safe-area-inset-right, 0px))"], ["padding-top", "calc(var(--s2) + var(--safe-top))"], ["position", "fixed"], ["z-index", "10"]]],
        ["", "html.is-art .art-bar", [["flex", "0 0 auto"]]],
        ["", "html.is-art .art-partial", [["flex", "0 0 auto"]]],
        ["", "html.is-art .art-stage", [["flex", "1 1 auto"], ["height", "auto"], ["min-height", "0"]]],
        ["", "html.is-art #error", [["inset-inline", "var(--s3)"], ["margin-bottom", "0"], ["margin-left", "0"], ["margin-right", "0"], ["margin-top", "0"], ["position", "fixed"], ["top", "calc(var(--s2) + var(--safe-top))"], ["z-index", "11"]]],
        ["", ".art-frame", [["background", "#fff"], ["border", "0"], ["display", "block"], ["height", "100%"], ["width", "100%"]]],
        ["", ".art-wait", [["align-items", "center"], ["background", "var(--surface)"], ["display", "flex"], ["flex-direction", "column"], ["gap", "var(--s3)"], ["inset", "0"], ["justify-content", "center"], ["padding-bottom", "var(--s5)"], ["padding-left", "var(--s5)"], ["padding-right", "var(--s5)"], ["padding-top", "var(--s5)"], ["position", "absolute"], ["text-align", "center"]]],
        ["", ".art-wait-text", [["color", "var(--ink-2)"], ["font-size", "var(--fs-sm)"], ["line-height", "var(--lh-sm)"], ["margin-bottom", "0"], ["margin-left", "0"], ["margin-right", "0"], ["margin-top", "0"]]],
        ["", ".art-spin", [["animation", "spin 0.9s linear infinite"], ["border", "3px solid var(--fill)"], ["border-radius", "50%"], ["border-top-color", "var(--accent)"], ["height", "32px"], ["width", "32px"]]],
        ["", ".art-wait.is-error .art-spin", [["display", "none"]]],
        ["", "#art-note.is-loading::before", [["animation", "spin 0.9s linear infinite"], ["border", "2px solid var(--fill)"], ["border-radius", "50%"], ["border-top-color", "var(--accent)"], ["content", "\"\""], ["display", "inline-block"], ["height", "12px"], ["margin-right", "8px"], ["vertical-align", "-1px"], ["width", "12px"]]],
        ["", ".pick", [["align-items", "center"], ["cursor", "pointer"], ["display", "flex"], ["gap", "var(--s3)"], ["min-height", "52px"], ["padding-bottom", "var(--s2)"], ["padding-left", "14px"], ["padding-right", "14px"], ["padding-top", "var(--s2)"]]],
        ["", ".pick + .pick", [["border-top", "1px solid var(--line)"]]],
        ["", ".pick input", [["accent-color", "var(--accent)"], ["flex", "0 0 auto"], ["height", "20px"], ["margin-bottom", "0"], ["margin-left", "0"], ["margin-right", "0"], ["margin-top", "0"], ["width", "20px"]]],
        ["", ".pick-text", [["flex", "1 1 auto"], ["min-width", "0"]]],
        ["", ".pick-all .shelf-label", [["color", "var(--accent)"]]],
        ["", ".pick-search", [["-webkit-appearance", "none"], ["appearance", "none"], ["background", "var(--surface)"], ["border", "0"], ["border-bottom", "1px solid var(--line)"], ["color", "var(--ink)"], ["display", "block"], ["font", "400 15px/20px var(--font)"], ["min-height", "44px"], ["padding-bottom", "0"], ["padding-left", "14px"], ["padding-right", "14px"], ["padding-top", "0"], ["width", "100%"]]],
        ["", ".pick-search:focus", [["box-shadow", "inset 0 0 0 2px var(--accent)"], ["outline", "none"]]],
        ["", ".pick-search::placeholder", [["color", "var(--ink-3)"]]],
        ["", ".pick-all", [["border-bottom", "1px solid var(--line)"]]],
        ["", ".pick-box", [["-webkit-overflow-scrolling", "touch"], ["overflow-y", "auto"], ["position", "relative"]]],
        ["", ".pick-box .pick-v", [["box-sizing", "border-box"], ["height", "52px"], ["inset-inline", "0"], ["min-height", "0"], ["position", "absolute"]]],
        ["", ".pick-box .pick-v + .pick-v", [["border-top", "0"]]],
        ["", ".pick-box .pick-v:not([aria-posinset=\"1\"])", [["box-shadow", "inset 0 1px 0 var(--line)"]]],
        ["", ".pick-spacer", [["width", "1px"]]],
        ["", ".pick-none, .pick-count", [["color", "var(--ink-3)"], ["font-size", "var(--fs-cap)"], ["line-height", "var(--lh-cap)"], ["margin-bottom", "0"], ["margin-left", "0"], ["margin-right", "0"], ["margin-top", "0"], ["padding-bottom", "var(--s2)"], ["padding-left", "14px"], ["padding-right", "14px"], ["padding-top", "var(--s2)"]]],
        ["", ".pick-count", [["border-top", "1px solid var(--line)"], ["color", "var(--accent)"], ["font-weight", "600"]]],
        ["", ".share-go", [["margin-top", "var(--s4)"]]],
        ["", ".access-what", [["color", "var(--ink)"], ["font-weight", "600"], ["overflow-wrap", "anywhere"]]],
        ["", ".access-row", [["gap", "var(--s3)"]]],
        ["", ".access-row .access-switch", [["-webkit-appearance", "none"], ["appearance", "none"], ["background", "var(--line)"], ["border-radius", "14px"], ["cursor", "pointer"], ["flex", "0 0 auto"], ["height", "28px"], ["margin-bottom", "0"], ["margin-left", "0"], ["margin-right", "0"], ["margin-top", "0"], ["position", "relative"], ["transition", "background var(--t-base) var(--ease)"], ["width", "46px"]]],
        ["", ".access-row .access-switch::after", [["background", "#fff"], ["border-radius", "50%"], ["box-shadow", "0 1px 2px rgba(0, 0, 0, 0.25)"], ["content", "\"\""], ["height", "22px"], ["left", "3px"], ["position", "absolute"], ["top", "3px"], ["transition", "left var(--t-base) var(--ease), right var(--t-base) var(--ease)"], ["width", "22px"]]],
        ["", ".access-row .access-switch:checked", [["background", "var(--accent)"]]],
        ["", ".access-row .access-switch:checked::after", [["left", "21px"]]],
        ["", ".access-row .access-switch:disabled", [["cursor", "default"], ["opacity", "0.55"]]],
        ["", ".share-now", [["display", "flex"], ["flex-direction", "column"], ["gap", "var(--s2)"]]],
        ["", ".share-person", [["background", "var(--surface)"], ["border", "1px solid var(--line)"], ["border-radius", "var(--r-card)"], ["overflow", "hidden"]]],
        ["", ".share-person .gone-toggle", [["color", "var(--ink)"], ["padding-bottom", "0"], ["padding-left", "14px"], ["padding-right", "14px"], ["padding-top", "0"]]],
        ["", ".share-items", [["border-top", "1px solid var(--line)"], ["padding-bottom", "var(--s3)"], ["padding-left", "14px"], ["padding-right", "14px"], ["padding-top", "0"]]],
        ["", ".share-item", [["align-items", "center"], ["display", "flex"], ["gap", "var(--s2)"], ["min-height", "44px"]]],
        ["", ".share-item + .share-item", [["border-top", "1px solid var(--line)"]]],
        ["", ".share-item-title", [["flex", "1 1 auto"], ["font-size", "var(--fs-sm)"], ["min-width", "0"], ["overflow", "hidden"], ["text-overflow", "ellipsis"], ["white-space", "nowrap"]]],
        ["", ".share-stop", [["background", "var(--danger-soft)"], ["border-radius", "var(--r-pill)"], ["color", "var(--danger-ink)"], ["flex", "0 0 auto"], ["font-size", "var(--fs-cap)"], ["font-weight", "600"], ["min-height", "32px"], ["padding-bottom", "0"], ["padding-left", "var(--s3)"], ["padding-right", "var(--s3)"], ["padding-top", "0"]]],
        ["", ".share-stop-all", [["margin-top", "var(--s3)"]]],
    ],
    ('@media (prefers-reduced-motion: reduce)', '.updates-check.is-checking .ic'): [
        ["@media (prefers-reduced-motion: reduce)", ".art-spin, #art-note.is-loading::before", [["animation", "none"]]],
    ],
}

def _expected_now(golden: list) -> list:
    # (the faces' own content: tests/test_miniapp_fonts.py)
    out = [r for r in _as_json(ltr_layout()) if r[1] == "@font-face"]
    assert len(out) == 10 and all(r[1] == "@font-face" for r in out)
    for ctx, sel, props in golden:
        if sel == ":root" and ctx in _ROOT_ADDED:
            props = sorted(props + _ROOT_ADDED[ctx])
        sel = _SELECTOR_GREW.get(sel, sel)
        if sel in _PERCENT_BEFORE:
            out.append([ctx, _PERCENT_AFTER, [p for p in props if p[0] != "content"]])
        else:
            out.append([ctx, sel, props])
        if sel == _APPEARANCE_AFTER:
            out.extend(_APPEARANCE_ADDED)
        out.extend(_UPDATES_CARD_ADDED.get((ctx, sel), []))
        out.extend(_APPEARANCE_SECTION_ADDED.get((ctx, sel), []))
        out.extend(_TASKS_ADDED.get((ctx, sel), []))
        out.extend(_USAGE_ADDED.get((ctx, sel), []))
        out.extend(_USAGE_TAB_ADDED.get((ctx, sel), []))
        out.extend(_FONTS_ADDED.get((ctx, sel), []))
        out.extend(_NARROW_ADDED.get((ctx, sel), []))
        out.extend(_EFFORT_ADDED.get((ctx, sel), []))
    return _four_tabs(_artifacts(_session_page(out)))


#: The Artifacts tab (2026-12-13): four tabs, so the bar scrolls sideways
#: instead of breaking a label or putting a count under it. The bar's own
#: rule gains these; each _FOUR_TABS entry is (selector, the rule's
#: properties before, after), None after dropping the rule.
_TABBAR_GAINS = [["overflow-x", "auto"], ["overscroll-behavior-x", "contain"],
                 ["scrollbar-width", "none"]]
_FOUR_TABS = [
    (".tabbar-btn", _USAGE_TAB_ADDED[("", ".tabbar-btn")][0][2],
     [["min-width", "max-content"], ["padding-bottom", "0"], ["padding-left", "6px"],
      ["padding-right", "6px"], ["padding-top", "0"]]),
    (".tabbar-label", _USAGE_TAB_ADDED[("", ".tabbar-btn")][1][2],
     [["line-height", "18px"], ["text-align", "center"], ["white-space", "nowrap"]]),
    (".tabbar-btn", _NARROW_ADDED[("", ".tabbar-btn")][0][2], None),
]


def _four_tabs(rules: list) -> list:
    out = []
    for ctx, sel, props in rules:
        if ctx == "" and sel == ".tabbar":
            props = sorted(props + _TABBAR_GAINS)
        for want_sel, before, after in _FOUR_TABS:
            if ctx == "" and sel == want_sel and props == before:
                props = after
                break
        if props is None:
            continue
        out.append([ctx, sel, props])
        if ctx == "" and sel == ".tabbar":
            out.append(["", ".tabbar::-webkit-scrollbar", [["display", "none"]]])
    return out


def _artifacts(rules: list) -> list:
    """*rules* with the artifacts rules after their anchors (an anchor may
    be a rule an earlier change added, so it runs over the result)."""
    out = []
    for ctx, sel, props in rules:
        out.append([ctx, sel, props])
        out.extend(_ARTIFACTS_ADDED.get((ctx, sel), []))
    return out


def _session_page(rules: list) -> list:
    """*rules* with the session page's changes applied (its anchors may
    be rules an earlier change added, so it runs over the result)."""
    out = []
    for ctx, sel, props in rules:
        if (ctx, sel) in _SESSION_PAGE_GONE:
            continue
        out.append([ctx, _SESSION_PAGE_RENAMED.get((ctx, sel), sel),
                    _SESSION_PAGE_CHANGED.get((ctx, sel), props)])
        out.extend(_SESSION_PAGE_ADDED.get((ctx, sel), []))
    return out


def test_ltr_layout_is_unchanged():
    got = _as_json(ltr_layout())
    if os.environ.get("AIPAGER_RECORD_CSS") == "1":
        GOLDEN.write_text("[\n" + ",\n".join(json.dumps(r, ensure_ascii=True) for r in got)
                          + "\n]\n", encoding="utf-8")
    want = _expected_now(json.loads(GOLDEN.read_text(encoding="utf-8")))
    assert [r[1] for r in got] == [r[1] for r in want]
    for g, w in zip(got, want):
        assert g == w, g[1]


def test_the_resolver_sees_a_swapped_side():
    """Guard the guard: logical padding with its two sides swapped
    resolves differently from the original."""
    a = resolve_ltr([("padding", "1px 2px 3px 4px")])
    assert a == resolve_ltr([("padding-block", "1px 3px"), ("padding-inline", "4px 2px")])
    assert a != resolve_ltr([("padding-block", "1px 3px"), ("padding-inline", "2px 4px")])
    assert resolve_ltr([("margin-inline-start", "auto")]) == {"margin-left": "auto"}
    assert resolve_ltr([("text-align", "start")]) == {"text-align": "left"}


# ---- right to left ------------------------------------------------------------------------

_PHYSICAL = re.compile(r"^(margin|padding)-(left|right)$|^(left|right)$|^border-(left|right)")
#: Deliberately physical: the safe-area insets are physical by nature, and
#: the toast is centred symmetrically (left: 50% with a -50% translate).
_ALLOWED_PHYSICAL = {("body", "padding"), ("#notice", "left")}


def _asymmetric(prop: str, value: str) -> bool:
    v = _values(value)
    return prop in ("margin", "padding") and len(v) == 4 and v[1] != v[3]


def test_no_physical_property_left():
    bad = []
    for ctx, sel, decls in rules():
        if _rtl_only(sel):
            continue
        for prop, value in decls:
            if (sel, prop) in _ALLOWED_PHYSICAL:
                continue
            if _PHYSICAL.search(prop) or _asymmetric(prop, value) or (
                    prop == "text-align" and value in ("left", "right")):
                bad.append((ctx, sel, prop, value))
    assert not bad, bad


def _rtl_rules() -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for _ctx, sel, decls in rules():
        for one in sel.split(","):
            one = one.strip()
            if one.startswith('html[dir="rtl"] '):
                out.setdefault(one[len('html[dir="rtl"] '):], {}).update(dict(decls))
    return out


def test_rtl_overrides():
    """Which way an icon points and where the menu grows from: what
    logical properties cannot say."""
    rtl = _rtl_rules()
    assert rtl[".chev"]["transform"] == "scaleX(-1)"                 # closed: points left
    assert rtl[".chev.is-open"]["transform"] == "rotate(90deg)"      # open: points down
    assert rtl[".is-open > .chev"]["transform"] == "rotate(90deg)"
    assert rtl[".grp-caret::before"]["transform"] == "rotate(45deg)"
    assert rtl[".grp.is-open .grp-caret::before"]["transform"] == "rotate(-45deg)"
    assert rtl[".icon-btn .ic"]["transform"] == "scaleX(-1)"         # the "open" arrow
    assert rtl[".menu"]["transform-origin"] == "top left"
    # The caret draws its corner on the inline end, so the override above
    # turns it the other way.
    caret = dict(next(d for _c, s, d in rules() if s == ".grp-caret::before"))
    assert "border-inline-end" in caret and "border-right" not in caret


def test_rtl_letter_spacing():
    """Tracking breaks joined Persian letters: none in right to left."""
    rtl = _rtl_rules()
    for sel in ("h1", ".sect-title", ".lamp-num", ".pulse-main", ".detail-label"):
        assert rtl[sel]["letter-spacing"] == "0", sel


def test_percent_is_text():
    """The ring's percent sign is a span the page fills with its language's
    sign, drawn exactly as the old CSS content was."""
    assert 'content: "%"' not in CSS
    pct = dict(next(d for _c, s, d in rules() if s == ".lamp-pct"))
    assert pct == {"font-size": "0.72em", "font-weight": "600", "opacity": "0.75"}


def test_the_token_rows_keep_a_layout_without_subgrid():
    """A WebView without subgrid drops ``grid-template-columns: subgrid``
    and keeps the row's own columns, declared before it in the same rule
    (the resolver above sees only the last one)."""
    rule = re.search(r"\.utable-row \{([^}]*)\}", _strip_comments(CSS)).group(1)
    own = rule.index("grid-template-columns: minmax(0, 1.4fr) repeat(4, minmax(0, 1fr));")
    assert own < rule.index("grid-template-columns: subgrid;")
