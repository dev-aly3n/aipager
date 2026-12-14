"""The Mini App stylesheet: "Lanterns" (roadmap 8.44).

Every session reads as a light source. A session that needs you is a
beacon (amber, a slow swell), a working one a lit lantern (the accent
colour, a soft breath), a resting one a steady lantern, and a finished one
an unlit lantern on a shelf. The context ring is the lantern's fuel gauge.

Flat Telegram-native surfaces: the canvas is Telegram's `secondary_bg`,
cards sit on `section_bg` with a hairline, and every colour derives from
the `--tg-theme-*` variables the SDK writes on <html>. Only the amber pair
is fixed (Telegram has no warning colour), picked by `html[data-scheme]`,
which the page mirrors from `WebApp.colorScheme`. There is deliberately no
`prefers-color-scheme` query: Telegram's theme always wins.

A NON-raw Python string. Never write a backslash in it: Python eats CSS
escapes (a `content:` escape once shipped as the literal text "F480").
Icons are inline SVG in the page, never CSS `content:` glyphs.
"""

from __future__ import annotations

CSS = """
  /* ---- fonts -----------------------------------------------------------
     Bundled with aipager and served by the daemon (aipager/miniapp/fonts.py,
     static/fonts/README.md), never from another host. The ranges are the
     ones Google Fonts splits these families by (the project site uses the
     same families): a phone downloads a file only when a font stack below
     names its family and the page holds a character in its range. */
  @font-face {
    font-family: "Vazirmatn"; font-style: normal; font-weight: 400 700; font-display: swap;
    src: url("/fonts/vazirmatn-33.003-arabic.woff2") format("woff2");
    unicode-range: U+0600-06FF, U+0750-077F, U+0870-0891, U+0897-08E1, U+08E3-08FF, U+200C-200E, U+2010-2011, U+204F, U+2E41, U+FB50-FDFF, U+FE70-FE74, U+FE76-FEFC;
  }
  @font-face {
    font-family: "Noto Sans Arabic"; font-style: normal; font-weight: 400 700; font-display: swap;
    src: url("/fonts/noto-sans-arabic-2.012-arabic.woff2") format("woff2");
    unicode-range: U+0600-06FF, U+0750-077F, U+0870-0891, U+0897-08E1, U+08E3-08FF, U+200C-200E, U+2010-2011, U+204F, U+2E41, U+FB50-FDFF, U+FE70-FE74, U+FE76-FEFC;
  }
  @font-face {
    font-family: "Be Vietnam Pro"; font-style: normal; font-weight: 400; font-display: swap;
    src: url("/fonts/be-vietnam-pro-1.002-400-vietnamese.woff2") format("woff2");
    unicode-range: U+0102-0103, U+0110-0111, U+0128-0129, U+0168-0169, U+01A0-01A1, U+01AF-01B0, U+0300-0301, U+0303-0304, U+0308-0309, U+0323, U+0329, U+1EA0-1EF9, U+20AB;
  }
  @font-face {
    font-family: "Be Vietnam Pro"; font-style: normal; font-weight: 400; font-display: swap;
    src: url("/fonts/be-vietnam-pro-1.002-400-latin.woff2") format("woff2");
    unicode-range: U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD;
  }
  @font-face {
    font-family: "Be Vietnam Pro"; font-style: normal; font-weight: 500; font-display: swap;
    src: url("/fonts/be-vietnam-pro-1.002-500-vietnamese.woff2") format("woff2");
    unicode-range: U+0102-0103, U+0110-0111, U+0128-0129, U+0168-0169, U+01A0-01A1, U+01AF-01B0, U+0300-0301, U+0303-0304, U+0308-0309, U+0323, U+0329, U+1EA0-1EF9, U+20AB;
  }
  @font-face {
    font-family: "Be Vietnam Pro"; font-style: normal; font-weight: 500; font-display: swap;
    src: url("/fonts/be-vietnam-pro-1.002-500-latin.woff2") format("woff2");
    unicode-range: U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD;
  }
  @font-face {
    font-family: "Be Vietnam Pro"; font-style: normal; font-weight: 600; font-display: swap;
    src: url("/fonts/be-vietnam-pro-1.002-600-vietnamese.woff2") format("woff2");
    unicode-range: U+0102-0103, U+0110-0111, U+0128-0129, U+0168-0169, U+01A0-01A1, U+01AF-01B0, U+0300-0301, U+0303-0304, U+0308-0309, U+0323, U+0329, U+1EA0-1EF9, U+20AB;
  }
  @font-face {
    font-family: "Be Vietnam Pro"; font-style: normal; font-weight: 600; font-display: swap;
    src: url("/fonts/be-vietnam-pro-1.002-600-latin.woff2") format("woff2");
    unicode-range: U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD;
  }
  @font-face {
    font-family: "Be Vietnam Pro"; font-style: normal; font-weight: 700; font-display: swap;
    src: url("/fonts/be-vietnam-pro-1.002-700-vietnamese.woff2") format("woff2");
    unicode-range: U+0102-0103, U+0110-0111, U+0128-0129, U+0168-0169, U+01A0-01A1, U+01AF-01B0, U+0300-0301, U+0303-0304, U+0308-0309, U+0323, U+0329, U+1EA0-1EF9, U+20AB;
  }
  @font-face {
    font-family: "Be Vietnam Pro"; font-style: normal; font-weight: 700; font-display: swap;
    src: url("/fonts/be-vietnam-pro-1.002-700-latin.woff2") format("woff2");
    unicode-range: U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD;
  }
  /* ---- tokens --------------------------------------------------------
     Type 12/14/16/20/28, a 4-pt spacing scale, four radii, three
     durations and one easing. Colours derive from Telegram's theme. */
  :root {
    --font: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    --mono: ui-monospace, SFMono-Regular, Menlo, monospace;
    --fs-cap: 12px; --lh-cap: 16px;
    --fs-sm: 14px; --lh-sm: 20px;
    --fs-body: 16px; --lh-body: 22px;
    --fs-title: 20px; --lh-title: 26px;
    --fs-display: 28px; --lh-display: 34px;
    --s1: 4px; --s2: 8px; --s3: 12px; --s4: 16px; --s5: 24px; --s6: 32px;
    --r-chip: 10px; --r-ctl: 14px; --r-card: 20px; --r-pill: 999px;
    --t-fast: 120ms; --t-base: 200ms; --t-enter: 240ms;
    --ease: cubic-bezier(.2, .8, .2, 1);
    --shadow-sheet: 0 16px 48px rgba(0, 0, 0, 0.22), 0 2px 8px rgba(0, 0, 0, 0.10);
    --safe-top: max(env(safe-area-inset-top, 0px), calc(var(--tg-safe-area-inset-top, 0px) + var(--tg-content-safe-area-inset-top, 0px)));
    --safe-bottom: max(env(safe-area-inset-bottom, 0px), calc(var(--tg-safe-area-inset-bottom, 0px) + var(--tg-content-safe-area-inset-bottom, 0px)));

    --canvas: var(--tg-theme-secondary-bg-color, #f1f1f1);
    --surface: var(--tg-theme-section-bg-color, var(--tg-theme-bg-color, #ffffff));
    --ink: var(--tg-theme-text-color, #000000);
    --ink-2: color-mix(in srgb, var(--ink) 72%, var(--surface));
    --ink-3: color-mix(in srgb, var(--ink) 58%, var(--surface));
    --line: var(--tg-theme-section-separator-color, color-mix(in srgb, var(--ink) 12%, var(--surface)));
    --fill: color-mix(in srgb, var(--ink) 6%, var(--surface));
    --track: color-mix(in srgb, var(--ink) 8%, var(--canvas));
    /* A meter's empty part on a card (--track is mixed with the canvas,
       which in a dark theme is as dark as the card). */
    --meter-track: color-mix(in srgb, var(--ink) 16%, var(--surface));
    /* The 7-day chart: other days a quiet tint of the accent, a baseline. */
    --chart-rest: color-mix(in srgb, var(--accent) 42%, var(--surface));
    --chart-base: color-mix(in srgb, var(--ink) 35%, var(--surface));
    --accent: var(--tg-theme-button-color, #2481cc);
    --on-accent: var(--tg-theme-button-text-color, #ffffff);
    --lamp-work: var(--accent);
    --lamp-work-soft: color-mix(in srgb, var(--accent) 16%, var(--surface));
    --lamp-need: #cc7000;
    --need-ink: #9a4a00;
    --need-soft: color-mix(in srgb, var(--lamp-need) 14%, var(--surface));
    --lamp-rest: var(--ink-3);
    --lamp-out: color-mix(in srgb, var(--ink) 30%, var(--surface));
    --danger-ink: color-mix(in srgb, var(--tg-theme-destructive-text-color, #dc2626) 60%, var(--ink));
    --danger-soft: color-mix(in srgb, var(--tg-theme-destructive-text-color, #dc2626) 12%, var(--surface));
    /* A warning (Telegram has no warning colour): the amber pair. */
    --warn-ink: var(--need-ink);
    --warn-soft: var(--need-soft);
    --warn-line: var(--lamp-need);
    --scrim: rgba(0, 0, 0, 0.45);
  }
  /* The amber pair for a dark Telegram theme. */
  html[data-scheme="dark"] {
    --lamp-need: #ffb347;
    --need-ink: #ffb347;
    --scrim: rgba(0, 0, 0, 0.6);
    color-scheme: dark;
  }
  html[data-scheme="light"] { color-scheme: light; }
  /* Each script in the font people expect for it, as on the project
     site: the bundled Vazirmatn (Persian), Noto Sans Arabic (Arabic) and
     Be Vietnam Pro (Vietnamese, all text), and the platform's own CJK UI
     font for Korean and Chinese. The system stack stays behind each one,
     and code stays monospace with the script font behind it, so Persian
     or Arabic inside code still has its letters. Every other language
     keeps the system font. <html lang> follows the page's language. */
  :root:lang(fa) {
    --font: "Vazirmatn", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    --mono: ui-monospace, SFMono-Regular, Menlo, "Vazirmatn", monospace;
  }
  :root:lang(ar) {
    --font: "Noto Sans Arabic", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    --mono: ui-monospace, SFMono-Regular, Menlo, "Noto Sans Arabic", monospace;
  }
  :root:lang(vi) {
    --font: "Be Vietnam Pro", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  }
  :root:lang(ko) {
    --font: "Apple SD Gothic Neo", "Noto Sans KR", "Malgun Gothic", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  }
  :root:lang(zh) {
    --font: "PingFang SC", "Noto Sans SC", "Microsoft YaHei", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  }
  /* A WebView without color-mix loses the hierarchy, never legibility. */
  @supports not (color: color-mix(in srgb, red 50%, blue)) {
    :root {
      --ink-2: var(--ink);
      --ink-3: var(--ink);
      --line: var(--tg-theme-section-separator-color, #d9d9d9);
      --fill: var(--tg-theme-secondary-bg-color, #f1f1f1);
      --track: var(--tg-theme-section-separator-color, #d9d9d9);
      --meter-track: var(--tg-theme-section-separator-color, #d9d9d9);
      --chart-rest: var(--tg-theme-hint-color, #999999);
      --chart-base: var(--ink);
      --lamp-work-soft: var(--surface);
      --need-soft: var(--surface);
      --lamp-out: var(--tg-theme-hint-color, #999999);
      --danger-ink: var(--ink);
      --danger-soft: var(--surface);
    }
  }

  /* ---- base ------------------------------------------------------------ */
  * { box-sizing: border-box; }
  [hidden] { display: none !important; }
  html {
    background: var(--canvas);
    -webkit-text-size-adjust: 100%;
  }
  body {
    margin: 0;
    min-height: 100vh;
    padding: 0 max(var(--s4), env(safe-area-inset-right, 0px)) calc(var(--s6) + var(--safe-bottom)) max(var(--s4), env(safe-area-inset-left, 0px));
    background: var(--canvas);
    color: var(--ink);
    font: 400 var(--fs-body)/var(--lh-body) var(--font);
    -webkit-font-smoothing: antialiased;
    -webkit-tap-highlight-color: transparent;
  }
  button {
    margin: 0;
    padding: 0;
    border: 0;
    background: none;
    color: inherit;
    font: inherit;
    text-align: inherit;
    cursor: pointer;
    -webkit-appearance: none;
    appearance: none;
  }
  button:disabled { cursor: default; }
  :focus:not(:focus-visible) { outline: none; }
  :focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .sprite { position: absolute; width: 0; height: 0; overflow: hidden; }
  .ic {
    flex: 0 0 auto;
    width: 20px;
    height: 20px;
    fill: none;
    stroke: currentColor;
    stroke-width: 1.75;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
  .num, .tile-meta, .tile-age, .beacon-age, .shelf-age, .pulse-sub, .lamp-num,
  .d-state, .facts dd, .act-chip, .daemon-line, .badge, .updates-row {
    font-variant-numeric: tabular-nums;
  }

  /* Views fade and rise in. A CSS animation on the section itself, so it
     replays whenever showView unhides one, with no script. No fill mode:
     once it ends the section carries no transform, so nothing inside it
     is trapped in a stacking context (the action menu relies on that). */
  section:not([hidden]) { animation: view-in 220ms var(--ease); }

  /* ---- header ---------------------------------------------------------- */
  .app-head {
    display: flex;
    align-items: center;
    gap: var(--s3);
    padding: calc(var(--s4) + var(--safe-top)) 0 var(--s4);
  }
  .brand { display: flex; align-items: center; gap: var(--s3); flex: 1 1 auto; min-width: 0; }
  .brand-mark {
    flex: 0 0 auto;
    width: 40px;
    height: 40px;
    padding: 8px;
    border-radius: 13px;
    color: var(--accent);
    background: var(--lamp-work-soft);
    border: 1px solid var(--line);
  }
  .brand-text { min-width: 0; }
  h1 {
    margin: 0;
    font-size: var(--fs-title);
    line-height: var(--lh-title);
    font-weight: 700;
    letter-spacing: -0.01em;
  }
  .daemon-line {
    font-size: var(--fs-cap);
    line-height: var(--lh-cap);
    color: var(--ink-3);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .conn {
    flex: 0 0 auto;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    min-height: 28px;
    padding: 0 10px;
    border-radius: var(--r-pill);
    font-size: var(--fs-cap);
    line-height: var(--lh-cap);
    font-weight: 600;
    color: var(--ink-2);
    background: var(--surface);
    border: 1px solid var(--line);
  }
  .conn::before {
    content: "";
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: currentColor;
  }
  .conn-reconnecting { color: var(--need-ink); background: var(--need-soft); }
  .conn-offline { color: var(--danger-ink); background: var(--danger-soft); }

  /* ---- a warning callout (the amber tokens, never a colour of its own) --- */
  .callout-warning {
    margin: var(--s3) 0;
    padding: var(--s3) var(--s4);
    border-radius: var(--r-card);
    border: 1px solid var(--warn-line);
    border-inline-start-width: 4px;
    color: var(--ink);
    background: var(--warn-soft);
    overflow-wrap: anywhere;
  }
  .callout-warning p { margin: 0 0 var(--s2); }
  .callout-title { font-weight: 700; color: var(--warn-ink); }
  /* The running-sessions step in the confirm dialog: the warning and the
     per-session report read from the start edge, not centred. */
  .modal-extra { margin: 0 0 var(--s4); text-align: start; overflow-wrap: anywhere; }
  .modal-extra .callout-warning { margin: 0; }
  .modal-extra .callout-warning p:last-child { margin-bottom: 0; }
  .ns-report { max-height: 50vh; overflow-y: auto; }
  .ns-lines { margin: 0 0 var(--s2); padding: 0; list-style: none; }
  .ns-lines li { display: flex; flex-wrap: wrap; gap: var(--s2); padding: 2px 0; }
  .ns-name { font-weight: 600; }

  /* ---- top-level tabs: a segmented control ------------------------------ */
  /* Four tabs (Artifacts, 2026-12-13): equal widths when they fit; when
     they do not (a narrow phone, a long language), the bar scrolls
     sideways inside itself and no label breaks. */
  .tabbar {
    display: flex;
    gap: 4px;
    margin: 0 0 var(--s4);
    padding: 4px;
    border-radius: 17px;
    background: var(--track);
    overflow-x: auto;
    overscroll-behavior-x: contain;
    scrollbar-width: none;
  }
  .tabbar::-webkit-scrollbar { display: none; }
  .tabbar-btn {
    flex: 1 1 0;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: var(--s2);
    min-height: 44px;
    border-radius: 13px;
    font-size: 14px;
    font-weight: 600;
    color: var(--ink-2);
    transition: background var(--t-base) var(--ease), color var(--t-base) var(--ease);
  }
  /* A tab is never narrower than its label (and its count): past the
     bar's width the bar scrolls. */
  .tabbar-btn { min-width: max-content; padding: 0 6px; }
  .tabbar-label { line-height: 18px; text-align: center; white-space: nowrap; }
  .tabbar-btn.is-active {
    color: var(--ink);
    background: var(--surface);
    box-shadow: 0 1px 3px rgba(0, 0, 0, 0.08), 0 0 0 1px var(--line);
  }
  /* Chat switcher (roadmap 8.73): only for someone in two or more chats.
     Scrolls sideways inside itself, never the page. */
  .chat-switch {
    display: flex;
    gap: var(--s2);
    margin: 0 0 var(--s3);
    overflow-x: auto;
    scrollbar-width: none;
  }
  .chat-chip {
    flex: 0 0 auto;
    max-width: 70%;
    min-height: 44px;
    padding: 0 var(--s4);
    border-radius: 22px;
    font-size: 14px;
    font-weight: 600;
    color: var(--ink-2);
    background: var(--track);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .chat-chip.is-active {
    color: var(--ink);
    background: var(--surface);
    box-shadow: 0 1px 3px rgba(0, 0, 0, 0.08), 0 0 0 1px var(--line);
  }
  .badge {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-width: 20px;
    height: 20px;
    padding: 0 6px;
    border-radius: var(--r-pill);
    font-size: var(--fs-cap);
    font-weight: 700;
    color: var(--surface);
    background: var(--need-ink);
  }

  /* ---- fatal line and toast ------------------------------------------ */
  #error {
    display: none;
    position: relative;
    margin: 0 0 var(--s4);
    padding-block: var(--s3);
    padding-inline: 22px var(--s4);
    border-radius: var(--r-ctl);
    font-size: var(--fs-sm);
    line-height: var(--lh-sm);
    color: var(--ink);
    background: var(--surface);
    border: 1px solid var(--line);
  }
  /* An inset bar, not a border or inset shadow: either follows the
     corner radius and draws a crescent. */
  #error::before {
    content: "";
    position: absolute;
    inset-inline-start: 8px;
    top: 10px;
    bottom: 10px;
    width: 4px;
    border-radius: 2px;
    background: var(--lamp-need);
  }
  /* A floating toast, never an in-flow banner (an in-flow one shoved the
     page down and back under the finger). TOP-anchored: a bottom-anchored
     fixed element can render below the fold while the sheet is not fully
     expanded. z-index 70 sits above the dialog (60) and its scrim (50). */
  #notice {
    position: fixed;
    left: 50%;
    top: calc(var(--s3) + var(--safe-top));
    z-index: 70;
    display: flex;
    align-items: center;
    gap: 10px;
    width: max-content;
    max-width: min(92vw, 26rem);
    padding-block: 8px;
    padding-inline: 8px 16px;
    border-radius: var(--r-pill);
    font-size: var(--fs-sm);
    line-height: var(--lh-sm);
    color: var(--ink);
    background: var(--surface);
    border: 1px solid var(--line);
    box-shadow: var(--shadow-sheet);
    opacity: 0;
    pointer-events: none;
    transform: translate(-50%, -12px);
    transition: opacity 180ms var(--ease), transform 180ms var(--ease);
  }
  #notice.is-visible { opacity: 1; transform: translate(-50%, 0); }
  .toast-icon {
    flex: 0 0 auto;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 26px;
    height: 26px;
    border-radius: 50%;
    font-size: 14px;
    font-weight: 700;
    line-height: 1;
  }
  #notice.toast-ok .toast-icon { color: var(--on-accent); background: var(--accent); }
  #notice.toast-err .toast-icon { color: var(--surface); background: var(--danger-ink); }
  #notice.toast-info .toast-icon { color: var(--ink-2); background: var(--fill); }
  .toast-text { min-width: 0; }

  /* ---- shared pieces ---------------------------------------------------- */
  .sect-title {
    display: flex;
    align-items: center;
    gap: var(--s2);
    margin: var(--s5) var(--s1) var(--s2);
    font-size: 13px;
    line-height: 18px;
    font-weight: 600;
    letter-spacing: 0.01em;
    color: var(--ink-3);
  }
  .sect-note, .note {
    margin: var(--s2) var(--s1) 0;
    font-size: 13px;
    line-height: 18px;
    color: var(--ink-3);
  }
  .muted { padding: var(--s3) var(--s4); font-size: var(--fs-sm); line-height: var(--lh-sm); color: var(--ink-3); }
  .card {
    margin-top: var(--s3);
    padding: var(--s4);
    border-radius: var(--r-card);
    background: var(--surface);
    border: 1px solid var(--line);
  }
  .card-head { display: flex; align-items: center; gap: var(--s3); margin-bottom: var(--s3); }
  .card-icon {
    display: grid;
    place-items: center;
    width: 34px;
    height: 34px;
    border-radius: 11px;
    color: var(--accent);
    background: var(--lamp-work-soft);
  }
  .card-title { margin: 0; font-size: var(--fs-body); line-height: var(--lh-body); font-weight: 600; }
  .primary {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: var(--s2);
    min-height: 48px;
    padding: 0 var(--s5);
    border-radius: var(--r-ctl);
    font-size: var(--fs-body);
    font-weight: 600;
    background: var(--tg-theme-button-color, #2481cc);
    color: var(--tg-theme-button-text-color, #ffffff);
    transition: transform var(--t-fast) var(--ease), opacity var(--t-base) var(--ease);
  }
  .primary:disabled { opacity: 0.45; }
  .primary.block { display: flex; width: 100%; }
  /* The beacon's own call to action, in the beacon's own colour. */
  .primary.btn-need { color: var(--surface); background: var(--need-ink); }
  .icon-btn {
    flex: 0 0 auto;
    display: grid;
    place-items: center;
    width: 48px;
    min-height: 48px;
    border-radius: var(--r-ctl);
    color: var(--ink);
    background: var(--surface);
    border: 1px solid var(--line);
  }
  .fab {
    flex: 0 0 auto;
    display: grid;
    place-items: center;
    width: 48px;
    height: 48px;
    border-radius: 16px;
    color: var(--on-accent);
    background: var(--accent);
    box-shadow: 0 6px 18px color-mix(in srgb, var(--accent) 35%, transparent);
    transition: transform var(--t-fast) var(--ease);
  }
  .fab .ic { width: 24px; height: 24px; stroke-width: 2.2; }
  .tile:active, .primary:active, .fab:active, .pill:active, .chip:active,
  .beacon-body:active, .icon-btn:active, .shelf-row:active, .kebab:active {
    transform: scale(0.98);
  }

  /* ---- the lamp: a context ring around a number or an icon ------------
     The ring is a conic gradient masked to a 4px band on ::before, so the
     percentage is ONE custom property (--pct, 0-100) and the contents
     stay unmasked. ::after is the working lantern's halo. */
  .lamp {
    --lamp-c: var(--lamp-rest);
    --ring: 4px;
    position: relative;
    isolation: isolate;
    flex: 0 0 auto;
    display: grid;
    place-items: center;
    width: 44px;
    height: 44px;
    border-radius: 50%;
    color: var(--ink);
    background: var(--fill);
  }
  .lamp::before {
    content: "";
    position: absolute;
    inset: 0;
    border-radius: 50%;
    background: conic-gradient(var(--lamp-c) calc(var(--pct, 0) * 1%), var(--track) 0);
    -webkit-mask: radial-gradient(farthest-side, transparent calc(100% - var(--ring)), #000 calc(100% - var(--ring) + 0.5px));
    mask: radial-gradient(farthest-side, transparent calc(100% - var(--ring)), #000 calc(100% - var(--ring) + 0.5px));
  }
  .lamp .ic { position: relative; width: 20px; height: 20px; }
  .lamp-num {
    position: relative;
    font-size: 13px;
    line-height: 1;
    font-weight: 700;
    letter-spacing: -0.02em;
  }
  /* The ring's percent sign is text (the page writes it in its language's
     sign: ٪ in Persian), drawn as the old CSS "%" was. */
  .lamp-pct { font-size: 0.72em; font-weight: 600; opacity: 0.75; }
  .lamp-work { --lamp-c: var(--lamp-work); background: var(--lamp-work-soft); }
  .lamp-work::after {
    content: "";
    position: absolute;
    inset: -7px;
    z-index: -1;
    border-radius: 50%;
    background: radial-gradient(closest-side, color-mix(in srgb, var(--lamp-work) 34%, transparent) 55%, transparent 100%);
    opacity: 0.35;
    animation: breathe 2.4s ease-in-out infinite alternate;
  }
  .lamp-need { --lamp-c: var(--lamp-need); --pct: 100; color: var(--need-ink); background: var(--surface); }
  .lamp-out { --lamp-c: var(--lamp-out); --pct: 0; color: var(--ink-3); background: transparent; }
  .lamp-lg { --ring: 6px; width: 68px; height: 68px; }
  .lamp-lg .lamp-num { font-size: 20px; }
  .lamp-lg .ic { width: 26px; height: 26px; }
  .lamp-sm { --ring: 3px; width: 32px; height: 32px; }
  .lamp-sm .ic { width: 16px; height: 16px; }
  @supports not ((mask: radial-gradient(red, blue)) or (-webkit-mask: radial-gradient(red, blue))) {
    .lamp::before { background: none; border: var(--ring) solid var(--lamp-c); }
  }

  /* ---- sessions: the pulse sentence ------------------------------------- */
  .pulse-row { display: flex; align-items: center; gap: var(--s3); margin: 0 0 var(--s4); }
  .pulse { flex: 1 1 auto; min-width: 0; }
  .pulse-main {
    display: block;
    font-size: var(--fs-title);
    line-height: var(--lh-title);
    font-weight: 700;
    letter-spacing: -0.01em;
    text-wrap: balance;
  }
  .pulse-need { color: var(--need-ink); }
  .pulse-rest { color: var(--ink-2); }
  /* a line breaks only at a comma, never between "2" and "working" */
  .pulse-need, .pulse-work, .pulse-rest { white-space: nowrap; }
  .pulse-sub {
    display: block;
    margin-top: 2px;
    font-size: var(--fs-sm);
    line-height: var(--lh-sm);
    color: var(--ink-3);
  }

  /* ---- needs you: the beacon tray ------------------------------------ */
  .needs-you { margin: 0 0 var(--s5); }
  .sect-need { margin-top: 0; color: var(--need-ink); }
  .beacon-dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--lamp-need);
    box-shadow: 0 0 0 3px var(--need-soft);
    animation: beacon 1.6s ease-in-out infinite alternate;
  }
  .beacon-list { display: flex; flex-direction: column; gap: var(--s3); }
  .beacon {
    position: relative;
    isolation: isolate;
    padding-block: var(--s3);
    padding-inline: var(--s4) var(--s3);
    border-radius: var(--r-card);
    background: var(--need-soft);
    border: 1px solid color-mix(in srgb, var(--lamp-need) 45%, var(--surface));
  }
  /* The swell is a pseudo-element's opacity, never an animated shadow. */
  .beacon::before {
    content: "";
    position: absolute;
    inset: -1px;
    z-index: -1;
    border-radius: inherit;
    box-shadow: 0 0 0 1px var(--lamp-need), 0 8px 28px color-mix(in srgb, var(--lamp-need) 38%, transparent);
    opacity: 0.55;
    pointer-events: none;
    animation: beacon 1.6s ease-in-out infinite alternate;
  }
  .beacon-body {
    display: flex;
    align-items: flex-start;
    gap: var(--s3);
    width: 100%;
    min-height: 44px;
    padding: var(--s1) 0;
    border-radius: var(--r-ctl);
    text-align: start;
  }
  .beacon-text { display: flex; flex-direction: column; gap: 3px; flex: 1 1 auto; min-width: 0; }
  .beacon-top { display: flex; align-items: center; gap: var(--s2); min-width: 0; }
  .beacon-label {
    min-width: 0;
    font-size: var(--fs-body);
    line-height: var(--lh-body);
    font-weight: 700;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .kind-chip {
    flex: 0 0 auto;
    padding: 2px 8px;
    border-radius: var(--r-pill);
    font-size: var(--fs-cap);
    line-height: var(--lh-cap);
    font-weight: 600;
    color: var(--need-ink);
    background: color-mix(in srgb, var(--lamp-need) 16%, var(--surface));
  }
  .beacon-age {
    flex: 0 0 auto;
    margin-inline-start: auto;
    font-size: var(--fs-cap);
    line-height: var(--lh-cap);
    color: var(--ink-2);
  }
  /* A narrow phone: the age drops to its own line before the name is cut
     (Russian at 320px left one letter of it). */
  .beacon-top { flex-wrap: wrap; row-gap: 2px; }
  .beacon-summary {
    margin: 0;
    font-size: var(--fs-sm);
    line-height: var(--lh-sm);
    color: var(--ink);
    overflow-wrap: anywhere;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  .beacon-actions { display: flex; gap: var(--s2); margin-top: var(--s3); }
  .beacon-actions .primary { flex: 1 1 auto; }
  .beacon .note { margin: var(--s2) 0 0; color: var(--ink-2); }

  /* ---- sessions: the lantern grid ------------------------------------- */
  .lanterns { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--s3); }
  .tile {
    position: relative;
    display: flex;
    flex-direction: column;
    height: 132px;
    min-height: 44px;
    padding: var(--s3) 14px;
    border-radius: var(--r-card);
    text-align: start;
    overflow: hidden;
    background: var(--surface);
    border: 1px solid var(--line);
    transition: transform 260ms var(--ease), border-color var(--t-base) var(--ease);
  }
  .tile:active { transition-duration: var(--t-fast); }
  /* A working lantern spills a little light into its own tile. */
  .tile-busy {
    border-color: color-mix(in srgb, var(--lamp-work) 32%, var(--line));
    background: radial-gradient(130% 95% at 0% 0%, var(--lamp-work-soft) 0%, transparent 62%), var(--surface);
  }
  /* Waiting for its own background agents is working too. */
  .tile-tasks {
    border-color: color-mix(in srgb, var(--lamp-work) 32%, var(--line));
    background: radial-gradient(130% 95% at 0% 0%, var(--lamp-work-soft) 0%, transparent 62%), var(--surface);
  }
  .tile-top { display: flex; align-items: flex-start; justify-content: space-between; gap: var(--s2); }
  .tile-side { display: flex; flex-direction: column; align-items: flex-end; gap: 4px; min-width: 0; }
  .tile-state {
    padding: 2px 8px;
    border-radius: var(--r-pill);
    font-size: var(--fs-cap);
    line-height: var(--lh-cap);
    font-weight: 600;
    color: var(--ink-2);
    background: var(--fill);
    white-space: nowrap;
  }
  .tile-busy .tile-state { color: var(--ink); background: var(--lamp-work-soft); }
  .tile-tasks .tile-state { color: var(--ink); background: var(--lamp-work-soft); }
  .tile-age { font-size: var(--fs-cap); line-height: var(--lh-cap); color: var(--ink-3); white-space: nowrap; }
  /* A narrow phone (320px) or a long word ("đang làm việc", "waiting for
     2 agents"): the state word and its age never run under the ring or get
     cut. When they do not fit beside the ring they drop below it, take a
     second line if they must, and the tile grows to hold them (a row of
     tiles keeps one height). */
  .tile { height: auto; min-height: 132px; }
  .tile-top { flex-wrap: wrap; }
  .tile-side { flex: 1 1 auto; }
  .tile-state, .tile-age { max-width: 100%; white-space: normal; overflow-wrap: break-word; text-align: end; }
  .tile-state { border-radius: var(--r-chip); }
  .tile-project.tile-none { white-space: normal; overflow-wrap: break-word; }
  /* Korean wraps between words, never inside one. */
  :root:lang(ko) .tile-state, :root:lang(ko) .tile-age { word-break: keep-all; }
  /* Korean breaks between words on the session page, as it is read. */
  :root:lang(ko) #view-detail { word-break: keep-all; }
  /* 320px: a little less padding, so one long word ("desconhecido") fits. */
  @media (max-width: 359px) {
    .tile { padding-inline: 12px; }
    .tile-state { padding-inline: 6px; }
  }
  .tile-label, .tile-project, .tile-meta {
    display: block;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .tile-label { margin-top: auto; font-size: var(--fs-body); line-height: var(--lh-body); font-weight: 700; }
  .tile-project { font-size: var(--fs-sm); line-height: 18px; color: var(--ink-2); }
  .tile-meta { margin-top: 2px; font-size: var(--fs-cap); line-height: var(--lh-cap); color: var(--ink-3); }
  .is-new { animation: rise-in var(--t-enter) var(--ease); }
  .skel.skel-tile {
    display: flex;
    flex-direction: column;
    gap: 8px;
    height: 132px;
    padding: var(--s3) 14px;
    border-radius: var(--r-card);
    background: var(--surface);
    border: 1px solid var(--line);
  }
  .skel-ring { width: 44px; height: 44px; margin-bottom: auto; border-radius: 50%; background: var(--fill); }
  .skel-bar { height: 12px; border-radius: 6px; background: var(--fill); }
  .pulse .skel { height: 22px; background: var(--track); }

  /* ---- finished: the shelf --------------------------------------------- */
  .shelf { margin-top: var(--s5); }
  .gone-toggle {
    display: flex;
    align-items: center;
    gap: var(--s2);
    width: 100%;
    min-height: 44px;
    padding: 0 var(--s1);
    font-size: var(--fs-sm);
    line-height: var(--lh-sm);
    font-weight: 600;
    color: var(--ink-2);
  }
  .gone-toggle .chev { margin-inline-start: auto; }
  .shelf-list {
    display: flex;
    flex-direction: column;
    margin-top: var(--s1);
    border-radius: var(--r-card);
    overflow: hidden;
    background: var(--surface);
    border: 1px solid var(--line);
  }
  .shelf-row {
    display: flex;
    align-items: center;
    gap: var(--s3);
    width: 100%;
    min-height: 56px;
    padding: var(--s2) 14px;
    text-align: start;
  }
  .shelf-row + .shelf-row { border-top: 1px solid var(--line); }
  .shelf-text { flex: 1 1 auto; min-width: 0; }
  .shelf-label, .shelf-meta { display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .shelf-label { font-size: 15px; line-height: 20px; font-weight: 600; color: var(--ink-2); }
  .shelf-meta { font-size: var(--fs-cap); line-height: var(--lh-cap); color: var(--ink-3); }
  .shelf-age { flex: 0 0 auto; font-size: var(--fs-cap); color: var(--ink-3); }

  /* ---- empty ------------------------------------------------------------ */
  .empty {
    display: flex;
    flex-direction: column;
    align-items: center;
    padding: var(--s6) var(--s4);
    text-align: center;
  }
  .empty-lamp {
    display: grid;
    place-items: center;
    width: 96px;
    height: 96px;
    margin-bottom: var(--s5);
    border-radius: 50%;
    color: var(--ink-3);
    border: 2px dashed var(--lamp-out);
  }
  .empty-lamp .ic { width: 40px; height: 40px; stroke-width: 1.5; }
  .empty-title { margin: 0; font-size: var(--fs-title); line-height: var(--lh-title); font-weight: 700; }
  .empty-text {
    max-width: 260px;
    margin: 6px 0 var(--s5);
    font-size: var(--fs-sm);
    line-height: var(--lh-sm);
    color: var(--ink-2);
    text-wrap: balance;
  }

  /* ---- skeletons: the shape of what is coming ------------------------ */
  .skel { position: relative; overflow: hidden; border-radius: 8px; background: var(--fill); }
  .skel::after {
    content: "";
    position: absolute;
    inset: 0;
    background: linear-gradient(90deg, transparent, color-mix(in srgb, var(--surface) 70%, transparent), transparent);
    transform: translateX(-100%);
    animation: skel 1.4s ease-in-out infinite;
  }
  .skel-line { height: 14px; margin: 10px 0; }
  .w90 { width: 90%; }
  .w70 { width: 70%; }
  .w40 { width: 40%; }
  .skel-row { height: 52px; border-radius: 0; background: var(--surface); }
  .skel-row + .skel-row { border-top: 1px solid var(--line); }

  /* ---- session page ---------------------------------------------------- */
  .d-head { display: flex; align-items: flex-start; gap: var(--s4); padding: var(--s2) 0 var(--s4); }
  .d-head .kebab-wrap { margin-inline-start: auto; }
  .d-title { flex: 1 1 auto; min-width: 0; }
  .d-title-row { display: flex; align-items: center; gap: var(--s2); min-width: 0; }
  .detail-label {
    min-width: 0;
    font-size: var(--fs-title);
    line-height: var(--lh-title);
    font-weight: 700;
    letter-spacing: -0.01em;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .status {
    flex: 0 0 auto;
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 2px 8px;
    border-radius: var(--r-pill);
    font-size: var(--fs-cap);
    line-height: var(--lh-cap);
    font-weight: 600;
    color: var(--ink-2);
    background: var(--fill);
  }
  .status:empty { display: none; }
  .status::before { content: ""; width: 6px; height: 6px; border-radius: 50%; background: currentColor; }
  .status-busy { color: var(--ink); background: var(--lamp-work-soft); }
  .status-busy::before { background: var(--lamp-work); }
  .status-tasks { color: var(--ink); background: var(--lamp-work-soft); }
  .status-tasks::before { background: var(--lamp-work); }
  .status-waiting { color: var(--need-ink); background: var(--need-soft); }
  .status-gone { color: var(--ink-3); }
  .d-state-row { display: flex; align-items: center; gap: var(--s2); margin-top: 2px; min-width: 0; }
  .d-state { min-width: 0; font-size: var(--fs-sm); line-height: var(--lh-sm); color: var(--ink-2); }
  /* In the header the status is a dot leading the state sentence; its
     word stays in the DOM for screen readers. */
  .d-state-row .status { gap: 0; padding: 0; font-size: 0; line-height: 0; background: none; }
  .d-state-row .status::before { display: none; }
  /* The header lamp is a dot in the state's colour (no context number:
     Context has its meter in Info). */
  .d-head .lamp-sm { --ring: 10px; width: 20px; height: 20px; margin-block-start: 3px; }
  /* The pencil and the rename field's Save and Cancel: 44px targets
     around a small accent tile. Not .icon-btn, so the pencil never
     mirrors in a right-to-left page. */
  .d-edit { flex: 0 0 auto; display: grid; place-items: center; min-width: 44px; min-height: 44px; margin-block: -8px; border-radius: var(--r-ctl); color: var(--accent); }
  .d-edit .ic { width: 32px; height: 32px; padding: 7px; border-radius: 10px; background: var(--lamp-work-soft); }
  .d-edit-ok .ic { color: var(--on-accent); background: var(--accent); }
  .d-edit:disabled { opacity: 0.45; }
  .d-rename { flex: 1 1 auto; display: flex; align-items: center; gap: var(--s1); min-width: 0; }
  .d-rename .field-input { flex: 1 1 auto; min-width: 0; min-height: 44px; font-weight: 600; }
  .d-title .pill { margin-top: var(--s2); }
  .pill {
    flex: 0 0 auto;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    min-height: 44px;
    padding-block: 0;
    padding-inline: 12px 14px;
    border-radius: var(--r-pill);
    font-size: var(--fs-sm);
    font-weight: 600;
    color: var(--ink);
    background: var(--surface);
    border: 1px solid var(--line);
  }
  .pill .ic { width: 18px; height: 18px; }
  .pill-resume { background: var(--lamp-work-soft); }
  /* Positioning context for the menu, which hangs off the button. No
     filter, transform or backdrop-filter here: any of them would trap the
     menu's z-index under its own scrim. */
  .kebab-wrap { position: relative; flex: 0 0 auto; display: flex; }
  .kebab {
    display: grid;
    place-items: center;
    width: 44px;
    min-height: 44px;
    border-radius: 50%;
    color: var(--ink);
    background: var(--surface);
    border: 1px solid var(--line);
  }
  .kebab[aria-expanded="true"] { background: var(--fill); }
  .menu {
    position: absolute;
    top: calc(100% + 8px);
    inset-inline-end: 0;
    z-index: 60;
    min-width: 228px;
    max-width: min(300px, calc(100vw - 32px));
    padding: 6px;
    border-radius: 18px;
    background: var(--surface);
    box-shadow: var(--shadow-sheet);
    transform-origin: top right;
    animation: pop-in 180ms var(--ease);
  }
  .menu-item {
    display: flex;
    align-items: center;
    gap: var(--s3);
    width: 100%;
    min-height: 44px;
    padding: 10px 12px;
    border-radius: 12px;
    font-weight: 500;
    text-align: start;
    color: var(--ink);
  }
  .menu-item .ic { color: var(--ink-2); }
  .menu-item:active { background: var(--fill); }
  .menu-item.is-danger, .menu-item.is-danger .ic { color: var(--danger-ink); }
  .menu-item[disabled] { opacity: 0.45; }
  .menu-note { padding-block: 0 8px; padding-inline: 44px 12px; font-size: var(--fs-cap); line-height: var(--lh-cap); color: var(--ink-3); }
  .menu-divider { height: 1px; margin: 6px 10px; background: var(--line); }

  /* The session is waiting: the same beacon, on its own page. */
  .beacon-solo { margin: 0 0 var(--s4); padding: var(--s4); }
  .beacon-head { display: flex; align-items: center; gap: var(--s3); }
  .beacon-head .beacon-summary { flex: 1 1 auto; min-width: 0; -webkit-line-clamp: 4; }
  .beacon-solo .beacon-kicker { font-size: var(--fs-cap); line-height: var(--lh-cap); font-weight: 600; color: var(--need-ink); }

  /* Activity: the last few tool calls as lanterns on a string. */
  .activity {
    display: block;
    width: 100%;
    min-height: 44px;
    margin: 0 0 var(--s4);
    padding: 14px var(--s4);
    border-radius: var(--r-card);
    text-align: start;
    background: var(--surface);
    border: 1px solid var(--line);
  }
  .act-head { display: flex; align-items: center; justify-content: space-between; gap: var(--s2); margin-bottom: 12px; }
  .act-title { font-size: 13px; line-height: 18px; font-weight: 600; color: var(--ink-3); }
  .act-chips { display: flex; gap: 6px; }
  .act-chip {
    padding: 2px 8px;
    border-radius: var(--r-pill);
    font-size: var(--fs-cap);
    line-height: var(--lh-cap);
    font-weight: 600;
    color: var(--ink-2);
    background: var(--fill);
  }
  .beads { display: flex; align-items: center; gap: 18px; min-height: 16px; padding-inline-start: 1px; }
  .bead {
    position: relative;
    flex: 0 0 auto;
    width: 14px;
    height: 14px;
    border-radius: 50%;
    background: var(--lamp-work);
    border: 2px solid var(--lamp-work);
  }
  .bead + .bead::before {
    content: "";
    position: absolute;
    top: 50%;
    inset-inline-end: calc(100% + 2px);
    width: 18px;
    height: 2px;
    margin-top: -1px;
    border-radius: 2px;
    background: var(--line);
  }
  .bead-failed { background: var(--surface); border-color: var(--danger-ink); }
  .bead-running { background: var(--surface); animation: swell 1.6s ease-in-out infinite alternate; }
  .act-last {
    display: block;
    margin-top: 12px;
    font-family: var(--mono);
    font-size: 13px;
    line-height: 18px;
    color: var(--ink-2);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .preview {
    position: relative;
    padding-block: 14px;
    padding-inline: 20px var(--s4);
    border-radius: var(--r-card);
    font-size: 15px;
    line-height: 22px;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    background: var(--surface);
    border: 1px solid var(--line);
  }
  .preview::before {
    content: "";
    position: absolute;
    inset-inline-start: 8px;
    top: 14px;
    bottom: 14px;
    width: 3px;
    border-radius: 2px;
    background: var(--accent);
  }
  .preview.is-empty { color: var(--ink-3); }
  .preview.is-empty::before { background: var(--lamp-out); }
  .preview code {
    padding: 1px 5px;
    border-radius: 6px;
    font-family: var(--mono);
    font-size: 0.87em;
    background: var(--fill);
  }
  .facts {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 1px;
    margin: var(--s3) 0 0;
    border-radius: var(--r-card);
    overflow: hidden;
    background: var(--line);
    border: 1px solid var(--line);
  }
  .fact { min-width: 0; padding: 10px 14px; background: var(--surface); }
  .fact-wide { grid-column: 1 / -1; }
  .facts dt { font-size: var(--fs-cap); line-height: var(--lh-cap); color: var(--ink-3); }
  .facts dd {
    margin: 2px 0 0;
    font-size: 15px;
    line-height: 20px;
    font-weight: 600;
    overflow-wrap: anywhere;
  }
  .fact-mono dd { font-family: var(--mono); font-size: 13px; font-weight: 500; }
  .info-card .facts { margin-top: 0; }
  .fact-meter { margin-top: 6px; block-size: 4px; }

  /* ---- the session's Settings card: changed where it is shown -----------
     What the viewer can change is accent coloured; a read-only or
     disabled value is ink, with no chevron. */
  .set-card { border-radius: var(--r-card); overflow: hidden; background: var(--surface); border: 1px solid var(--line); }
  .set-row { display: flex; align-items: center; gap: var(--s3); width: 100%; min-height: 56px; padding: var(--s2) var(--s4); text-align: start; }
  .set-ic { flex: 0 0 auto; display: grid; place-items: center; width: 32px; height: 32px; border-radius: 10px; color: var(--accent); background: var(--lamp-work-soft); }
  .set-ic .ic { width: 18px; height: 18px; }
  /* Read-only or not live: the icons go quiet too, nothing reads tappable. */
  #detail-settings:not([data-state="on"]) .set-ic { color: var(--ink-3); background: var(--fill); }
  /* The label keeps its word (up to half the row); the value takes the
     rest and ends in an ellipsis when it must. */
  .set-label { flex: 0 0 auto; max-inline-size: 50%; font-weight: 500; overflow-wrap: anywhere; }
  .set-head .set-label:last-child { flex: 1 1 auto; max-inline-size: none; }
  .set-value { flex: 1 1 auto; min-width: 0; font-weight: 600; text-align: end; color: var(--accent); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .set-value.is-off { color: var(--ink-2); }
  .set-row:disabled .chev { display: none; }
  .set-card > .ctl-note { margin: 0; padding: 0 var(--s4) var(--s3); }
  .set-block { padding: var(--s3) var(--s4) var(--s4); border-top: 1px solid var(--line); }
  .set-head { display: flex; align-items: center; gap: var(--s3); min-height: 32px; }
  .ctl-note { margin: var(--s2) 0 0; font-size: 13px; line-height: 18px; color: var(--ink-3); }
  /* Effort: six stops on a track, filled up to the level in force (--at). */
  .effort-steps { position: relative; display: flex; margin-top: var(--s2); }
  .effort-steps::before, .effort-steps::after { content: ""; position: absolute; top: 50%; block-size: 4px; margin-top: -2px; border-radius: 2px; inset-inline-start: calc(100% / 12); }
  .effort-steps::before { inset-inline-end: calc(100% / 12); background: var(--meter-track); }
  .effort-steps::after { inline-size: calc((100% - 100% / 6) * var(--at, 0) / 5); background: var(--accent); }
  .effort-stop { position: relative; z-index: 1; flex: 1 1 0; min-width: 0; min-height: 44px; display: grid; place-items: center; border-radius: var(--r-chip); }
  .effort-dot { width: 12px; height: 12px; border-radius: 50%; background: var(--meter-track); }
  .effort-stop.is-fill .effort-dot { background: var(--accent); }
  .effort-stop[aria-checked="true"] .effort-dot { width: 22px; height: 22px; background: var(--on-accent); border: 4px solid var(--accent); }
  .effort-steps:not([data-state="on"])::after, .effort-steps:not([data-state="on"]) .is-fill .effort-dot { background: var(--ink-3); }
  .effort-steps:not([data-state="on"]) [aria-checked="true"] .effort-dot { background: var(--surface); border-color: var(--ink-3); }
  .effort-caps { display: flex; justify-content: space-between; gap: var(--s2); font-size: var(--fs-cap); line-height: var(--lh-cap); color: var(--ink-3); }
  /* Permissions: Ask | Auto | Full access; Full access in force is amber. */
  /* Each segment as wide as its words, the room left shared out; a
     segment whose word cannot fit moves to its own row (French at 320 px)
     instead of breaking it. */
  .mode-seg { display: flex; flex-wrap: wrap; gap: 2px; margin-top: var(--s3); padding: 3px; border-radius: var(--r-ctl); background: var(--fill); }
  .mode-seg-btn { flex: 1 1 auto; min-width: min-content; min-height: 44px; display: flex; align-items: center; justify-content: center; gap: 4px; padding: 2px 4px; border-radius: 11px; font-size: 13px; line-height: 17px; font-weight: 600; text-align: center; color: var(--accent); border: 1px solid transparent; }
  .mode-seg-btn .ic { width: 14px; height: 14px; }
  .mode-word { min-width: 0; }
  .mode-seg-btn[aria-checked="true"] { color: var(--ink); background: var(--surface); border-color: var(--line); }
  .mode-seg-btn.mode-full[aria-checked="true"] { color: var(--warn-ink); background: var(--warn-soft); border-color: var(--warn-line); }
  .mode-seg-btn:disabled { opacity: 0.45; }
  .mode-seg:not([data-state="on"]) .mode-seg-btn { color: var(--ink-2); }
  .mode-seg .mode-seg-btn[aria-checked="true"]:disabled { opacity: 1; }
  .mode-help { margin: var(--s2) 0 0; font-size: 13px; line-height: 18px; color: var(--ink-2); }
  .mode-help.is-warn { color: var(--warn-ink); }
  .link-btn {
    min-height: 44px;
    margin-top: var(--s1);
    padding: 0 var(--s1);
    font-size: var(--fs-sm);
    font-weight: 600;
    color: var(--danger-ink);
  }

  /* ---- grouped choices (settings, the model control, the new form) ---- */
  .groups { border-radius: var(--r-card); overflow: hidden; background: var(--surface); border: 1px solid var(--line); }
  .groups:empty { display: none; }
  .grp + .grp { border-top: 1px solid var(--line); }
  .grp-head {
    display: flex;
    align-items: center;
    gap: var(--s3);
    width: 100%;
    min-height: 52px;
    padding: 0 var(--s4);
    text-align: start;
  }
  .grp-title { flex: 0 0 auto; font-weight: 500; }
  .grp-value {
    flex: 1 1 auto;
    min-width: 0;
    text-align: end;
    padding: 4px 0;
    font-size: 15px;
    line-height: 20px;
    color: var(--ink-2);
    /* Real labels ("Don't apply any rule") outgrow the narrow form
       column: two balanced lines, then an ellipsis. */
    display: -webkit-box;
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 2;
    overflow: hidden;
    text-wrap: balance;
  }
  .grp-caret { flex: 0 0 auto; display: grid; place-items: center; width: 16px; height: 16px; }
  .grp-caret::before {
    content: "";
    width: 7px;
    height: 7px;
    margin-inline-start: -3px;
    border-inline-end: 2px solid var(--ink-3);
    border-bottom: 2px solid var(--ink-3);
    transform: rotate(-45deg);
    transition: transform var(--t-base) var(--ease);
  }
  .grp.is-open .grp-caret::before { margin: -3px 0 0; transform: rotate(45deg); }
  .grp-body { padding: var(--s1) 0 var(--s2); border-top: 1px solid var(--line); animation: fade-in 180ms var(--ease); }
  .choice {
    display: grid;
    grid-template-columns: 22px minmax(0, 1fr) auto;
    column-gap: var(--s3);
    align-items: center;
    width: 100%;
    min-height: 48px;
    padding: 10px var(--s4);
    text-align: start;
  }
  .choice::before {
    content: "";
    grid-column: 1;
    grid-row: 1 / span 2;
    width: 20px;
    height: 20px;
    border-radius: 50%;
    border: 2px solid var(--ink-3);
    transition: border-color var(--t-base) var(--ease);
  }
  .choice.is-active::before {
    border-color: var(--accent);
    background: radial-gradient(circle, var(--accent) 0 4.5px, transparent 5px);
  }
  .choice-new::before {
    content: "+";
    display: grid;
    place-items: center;
    font-size: 15px;
    font-weight: 700;
    line-height: 1;
    color: var(--accent);
    border-style: dashed;
    border-color: var(--accent);
  }
  .choice:disabled { opacity: 0.5; }
  .choice-main { grid-column: 2; grid-row: 1; }
  .choice.is-active .choice-main { font-weight: 600; }
  /* Button colours (Appearance): Telegram's three button styles. */
  .choice-main.swatch::before {
    content: "";
    display: inline-block;
    width: 12px;
    height: 12px;
    border-radius: 50%;
    margin-inline-end: 6px;
    vertical-align: -1px;
  }
  .swatch-blue::before { background: #3390ec; }
  .swatch-green::before { background: #31b545; }
  .swatch-red::before { background: #e53935; }
  .swatch-green-red::before { background: linear-gradient(90deg, #31b545 50%, #e53935 50%); }
  .tag {
    grid-column: 3;
    grid-row: 1;
    padding: 2px 8px;
    border-radius: var(--r-pill);
    font-size: var(--fs-cap);
    line-height: var(--lh-cap);
    font-weight: 600;
    color: var(--ink-2);
    background: var(--fill);
  }
  .choice-help {
    grid-column: 2 / span 2;
    grid-row: 2;
    margin-top: 1px;
    font-size: 13px;
    line-height: 18px;
    color: var(--ink-3);
    overflow-wrap: anywhere;
  }
  .reveal { padding-block: 2px var(--s3); padding-inline: 50px var(--s4); }
  .reveal-label { display: block; margin: 0 0 6px; font-size: var(--fs-cap); line-height: var(--lh-cap); font-weight: 600; color: var(--ink-3); }
  .reveal-note { margin-top: 6px; font-size: 13px; line-height: 18px; color: var(--ink-3); }
  .reveal-note:empty { display: none; }
  .reveal-note.is-error { color: var(--danger-ink); }
  /* A note read out as it changes (aria-live) stays in the tree while
     empty, taking no room, so its first message is announced too. */
  .reveal-note.is-live:empty { display: block; margin-top: 0; }
  .field-input {
    display: block;
    width: 100%;
    min-height: 48px;
    padding: 0 14px;
    border-radius: var(--r-ctl);
    font: 400 16px/22px var(--font);
    color: var(--ink);
    background: var(--surface);
    border: 1px solid var(--line);
    -webkit-appearance: none;
    appearance: none;
    transition: border-color var(--t-base) var(--ease), box-shadow var(--t-base) var(--ease);
  }
  .field-input:focus, .prefix-field:focus-within {
    outline: none;
    border-color: var(--accent);
    box-shadow: 0 0 0 3px var(--lamp-work-soft);
  }
  .field-input::placeholder, .prefix-input::placeholder { color: var(--ink-3); }
  .field-error { margin: 6px var(--s1) 0; font-size: 13px; line-height: 18px; color: var(--danger-ink); }
  .prefix-field {
    display: flex;
    align-items: center;
    min-height: 48px;
    border-radius: var(--r-ctl);
    overflow: hidden;
    background: var(--fill);
    border: 1px solid var(--line);
  }
  .prefix-text { padding-inline-start: 12px; font-family: var(--mono); font-size: 13px; color: var(--ink-3); white-space: nowrap; }
  .prefix-input {
    flex: 1 1 auto;
    min-width: 0;
    min-height: 46px;
    padding-block: 0;
    padding-inline: 6px 12px;
    border: 0;
    outline: none;
    font: 400 16px/22px var(--mono);
    color: var(--ink);
    background: transparent;
  }
  /* A secondary action beside the form's one primary button (the folder
     picker's Create folder): the primary's shape, ink on the soft accent
     fill (the working chip's pair, tests/test_miniapp_styles.py). */
  .primary.tonal {
    color: var(--ink);
    background: var(--lamp-work-soft);
    border: 1px solid var(--line);   /* still a button where the fill falls back to the card */
  }
  .reveal-action { margin-top: var(--s2); }

  /* ---- disclosures: changed files and the timeline ------------------ */
  .disclosures { margin-top: var(--s5); }
  .sect-toggle {
    display: flex;
    align-items: center;
    gap: var(--s2);
    width: 100%;
    min-height: 52px;
    padding: 0 var(--s4);
    font-weight: 500;
    text-align: start;
  }
  .disclosures > * + .sect-toggle { border-top: 1px solid var(--line); }
  .dis-title { flex: 1 1 auto; }
  .chev { width: 16px; height: 16px; color: var(--ink-3); transition: transform var(--t-base) var(--ease); }
  .chev.is-open, .is-open > .chev { transform: rotate(90deg); }
  .panel { max-height: 380px; overflow: auto; padding: var(--s1) 0; border-top: 1px solid var(--line); }
  .disclosures .sect-note { margin: 0; padding: var(--s3) var(--s4) 0; border-top: 1px solid var(--line); }
  .timeline-row { position: relative; padding-block: 7px; padding-inline: 40px var(--s4); font-size: 13px; line-height: 18px; overflow-wrap: anywhere; }
  .timeline-row::after { content: ""; position: absolute; inset-inline-start: 21px; top: 0; bottom: 0; width: 2px; background: var(--line); }
  .timeline-row::before {
    content: "";
    position: absolute;
    z-index: 1;
    inset-inline-start: 17px;
    top: 12px;
    width: 10px;
    height: 10px;
    border-radius: 50%;
    background: var(--surface);
    border: 2px solid var(--lamp-out);
  }
  .timeline-tool { font-family: var(--mono); font-size: 12.5px; }
  .timeline-tool::before { background: var(--lamp-work); border-color: var(--lamp-work); }
  .timeline-tool.state-failed::before { background: var(--surface); border-color: var(--danger-ink); }
  .timeline-tool.state-running::before { background: var(--surface); border-color: var(--lamp-work); }
  .timeline-commentary { color: var(--ink-2); }
  .diff-file + .diff-file { border-top: 1px solid var(--line); }
  .diff-file-header {
    display: flex;
    justify-content: space-between;
    gap: var(--s2);
    padding: 10px var(--s4);
    font-family: var(--mono);
    font-size: 13px;
    line-height: 18px;
    font-weight: 600;
    overflow-wrap: anywhere;
    cursor: pointer;
  }
  .diff-file-header .muted { padding: 0; font-weight: 400; }
  .diff-body { overflow-x: auto; font-family: var(--mono); font-size: 12px; line-height: 18px; background: var(--fill); }
  .diff-line { min-width: max-content; padding: 0 var(--s4); white-space: pre; }
  .diff-hunk { color: var(--ink-3); }
  .diff-add { background: color-mix(in srgb, #2da44e 18%, var(--surface)); }
  .diff-del { background: var(--danger-soft); }
  .diff-binary, .diff-truncated { padding: 10px var(--s4); font-size: 13px; line-height: 18px; color: var(--ink-3); }

  /* ---- new session: a guided card ------------------------------------ */
  .view-hero { display: flex; align-items: center; gap: var(--s4); padding: var(--s1) 0 var(--s5); }
  .view-title { margin: 0; font-size: var(--fs-title); line-height: var(--lh-title); font-weight: 700; }
  .view-sub { margin: 2px 0 0; font-size: var(--fs-sm); line-height: var(--lh-sm); color: var(--ink-2); }
  .steps { display: flex; flex-direction: column; gap: var(--s5); margin: 0; padding: 0; list-style: none; }
  .step { position: relative; padding-inline-start: 38px; }
  .step::after {
    content: "";
    position: absolute;
    inset-inline-start: 12px;
    top: 34px;
    bottom: -16px;
    width: 2px;
    border-radius: 2px;
    background: var(--line);
  }
  .step:last-child::after { display: none; }
  .step-num {
    position: absolute;
    inset-inline-start: 0;
    top: 0;
    display: grid;
    place-items: center;
    width: 26px;
    height: 26px;
    border-radius: 50%;
    font-size: 13px;
    font-weight: 700;
    color: var(--surface);
    background: var(--ink);
  }
  .step-more .step-num { color: var(--ink-2); background: var(--track); }
  .step-head { display: flex; align-items: center; min-height: 26px; margin: 0 0 10px; }
  .step-title { font-size: var(--fs-body); line-height: var(--lh-body); font-weight: 600; }
  .chips {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--s2);
    margin: 0 0 10px;
  }
  .chips-cap { flex: 0 0 auto; margin-inline-end: 2px; font-size: var(--fs-cap); font-weight: 600; color: var(--ink-3); }
  .chip {
    flex: 0 0 auto;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    min-height: 44px;
    max-width: 240px;
    padding-block: 0;
    padding-inline: 12px 14px;
    border-radius: 12px;
    font-size: var(--fs-sm);
    font-weight: 600;
    white-space: nowrap;
    color: var(--ink);
    background: var(--surface);
    border: 1px solid var(--line);
    transition: border-color var(--t-base) var(--ease), background var(--t-base) var(--ease);
  }
  .chip .ic { width: 16px; height: 16px; color: var(--ink-3); }
  .chip-sub { min-width: 0; font-weight: 400; color: var(--ink-2); overflow: hidden; text-overflow: ellipsis; }
  .chip.is-active { border-color: var(--accent); background: var(--lamp-work-soft); box-shadow: inset 0 0 0 1px var(--accent); }
  .chip.is-active .ic { color: var(--accent); }
  .disclosure {
    display: flex;
    align-items: center;
    gap: var(--s2);
    width: 100%;
    min-height: 44px;
    margin-top: -9px;
    font-weight: 600;
    color: var(--ink-2);
  }
  #new-advanced { display: flex; flex-direction: column; gap: var(--s3); margin-top: var(--s2); }
  #new-advanced .note { margin-top: -4px; }
  .new-summary {
    margin: var(--s5) 0 var(--s3);
    padding: var(--s3) 14px;
    border-radius: var(--r-ctl);
    font-size: 13px;
    line-height: 19px;
    color: var(--ink-2);
    background: var(--surface);
    border: 1px dashed var(--line);
  }
  /* Telegram's MainButton carries the primary action when it exists. */
  html.has-mainbutton #new-create { display: none; }

  /* ---- settings ------------------------------------------------------- */
  #settings-groups { margin-top: var(--s2); }
  #settings-appearance-groups { margin-top: var(--s2); }
  .updates { margin-top: var(--s5); }
  /* Updates: first on the tab, one quiet row until there is something to do. */
  #updates-block { margin-top: 0; margin-bottom: var(--s4); padding-top: var(--s3); padding-bottom: var(--s3); }
  .updates-head { display: flex; align-items: center; gap: var(--s3); min-height: 40px; }
  .updates-name { display: flex; align-items: baseline; gap: var(--s2); min-width: 0; flex: 1 1 auto; }
  .updates-version { font-size: 13px; line-height: 18px; color: var(--ink-3); }
  .updates-check {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    flex: 0 0 auto;
    min-height: 40px;
    margin-inline-end: calc(-1 * var(--s2));
    padding: 0 var(--s2);
    border-radius: var(--r-pill);
    font-size: var(--fs-sm);
    font-weight: 600;
    color: var(--accent);
  }
  .updates-check .ic { width: 18px; height: 18px; }
  .updates-check:disabled { color: var(--ink-3); }
  .updates-check.is-checking .ic { animation: spin 1.1s linear infinite; }
  .updates-actions:empty { display: none; }
  .updates-lines { display: flex; flex-direction: column; }
  .updates-row { padding: var(--s2) 0; font-size: var(--fs-sm); line-height: var(--lh-sm); }
  .updates-row + .updates-row { border-top: 1px solid var(--line); }
  .updates-small { margin-top: var(--s2); font-size: 13px; line-height: 18px; color: var(--ink-3); white-space: pre-line; }
  .updates-job {
    margin: var(--s2) 0;
    padding: 10px var(--s3);
    border-radius: 12px;
    font-size: var(--fs-sm);
    line-height: var(--lh-sm);
    white-space: pre-line;
    background: var(--fill);
  }
  /* The restart after an update: a working lantern whose ring turns. */
  .restart-row { display: flex; align-items: center; gap: var(--s3); }
  .restart-text { min-width: 0; }
  .lamp-spin { --pct: 28; }
  .lamp-spin::before { animation: spin 1.1s linear infinite; }
  .updates-actions { display: flex; flex-wrap: wrap; gap: var(--s2); margin-top: var(--s3); }
  .updates-actions .primary { flex: 1 1 auto; }
  .updates-again {
    min-height: 44px;
    padding: 0 var(--s4);
    border-radius: var(--r-pill);
    font-size: var(--fs-sm);
    font-weight: 600;
    color: var(--ink);
    background: var(--fill);
  }

  /* ---- artifacts: the list, the page, sharing ------------------------- */
  /* The list is the Artifacts tab's whole page: no gap above it. */
  .art-wrap { margin-top: 0; }
  .art-head { display: flex; align-items: center; gap: var(--s2); }
  .art-head .sect-title { flex: 1 1 auto; margin: 0 var(--s1); }
  .art-heading .ic { width: 16px; height: 16px; }
  /* Share: a filled button (the app's main button, small), with its icon. */
  .art-share-btn { flex: 0 0 auto; min-height: 36px; padding: 0 var(--s4); gap: 6px; border-radius: var(--r-pill); font-size: var(--fs-sm); }
  .art-share-btn .ic { width: 18px; height: 18px; }
  /* The list: cards in a grid, as in claude.ai's gallery (two across on a
     phone). claude.ai gives no picture of a page, so the preview panel
     shows the artifact's kind, each in its own tint. */
  .art-grid {
    position: relative;
    margin-top: var(--s3);
  }
  /* A row of cards, placed by the page (only rows near the screen are
     drawn); the gap is ART_GAP in the script. */
  .art-vrow {
    position: absolute;
    inset-inline: 0;
    display: grid;
    gap: var(--s3);
  }
  .art-card {
    display: flex;
    flex-direction: column;
    min-width: 0;
    padding: 0;
    text-align: start;
    color: var(--ink);
    background: var(--surface);
    border: 1px solid var(--line);
    border-radius: var(--r-ctl);
    overflow: hidden;
    transition: transform var(--t-base) var(--ease);
  }
  .art-card:active { transform: scale(0.98); }
  /* A card and, for the owner's own artifact, its ⋯ over the preview's
     top corner (the opens-on-claude.ai badge moves to the other one). */
  .art-cell { position: relative; display: flex; min-width: 0; }
  .art-cell > .art-card { flex: 1 1 auto; }
  .art-more {
    position: absolute;
    top: 0;
    inset-inline-end: 0;
    display: grid;
    place-items: center;
    width: 44px;
    height: 44px;
    color: var(--ink-2);
  }
  .art-more::before {
    content: "";
    position: absolute;
    inset: 8px;
    border-radius: 50%;
    background: var(--surface);
    box-shadow: 0 1px 3px rgba(0, 0, 0, 0.14);
  }
  .art-more .ic { position: relative; width: 18px; height: 18px; }
  .art-more:active::before { background: var(--fill); }
  .art-cell.has-more .art-out { inset-inline-end: auto; inset-inline-start: var(--s2); }
  .art-more-bar { flex: 0 0 auto; width: 36px; min-height: 36px; }
  .sheet-choice.art-act { flex-direction: row; align-items: center; justify-content: flex-start; gap: var(--s3); }
  .art-act > .ic { width: 20px; height: 20px; color: var(--accent); }
  .art-act-text { display: flex; flex-direction: column; min-width: 0; }
  .art-act.is-danger .sheet-name, .art-act.is-danger > .ic { color: var(--danger-ink); }
  .sheet-choice.art-act.is-danger { background: var(--danger-soft); }
  .art-thumb {
    position: relative;
    display: flex;
    align-items: center;
    justify-content: center;
    aspect-ratio: 16 / 10;
    min-height: 84px;
    color: var(--k);
    background: var(--fill);
  }
  .art-thumb .art-kind { width: 34px; height: 34px; }
  .art-k-page { --k: var(--accent); }
  .art-k-deck { --k: var(--lamp-need); }
  .art-k-doc { --k: #3b6fd9; }
  .art-k-sheet { --k: #1f9d55; }
  .art-k-design { --k: #8b5cf6; }
  .art-k-typed { --k: var(--ink-3); }
  html[data-scheme="dark"] .art-k-doc { --k: #7fa3f5; }
  html[data-scheme="dark"] .art-k-sheet { --k: #4cc488; }
  html[data-scheme="dark"] .art-k-design { --k: #b39dff; }
  @supports (color: color-mix(in srgb, red 50%, blue)) {
    .art-thumb { background: color-mix(in srgb, var(--k) 13%, var(--surface)); }
  }
  /* Opens only on claude.ai: a badge in the preview's corner. */
  .art-out {
    position: absolute;
    top: var(--s2);
    inset-inline-end: var(--s2);
    display: flex;
    align-items: center;
    justify-content: center;
    width: 26px;
    height: 26px;
    border-radius: 50%;
    color: var(--ink-2);
    background: var(--surface);
    box-shadow: 0 1px 3px rgba(0, 0, 0, 0.14);
  }
  .art-out .ic { width: 15px; height: 15px; }
  .art-text { display: flex; flex-direction: column; gap: 2px; min-width: 0; padding: var(--s2) var(--s3) var(--s3); }
  .art-name {
    display: -webkit-box;
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 2;
    overflow: hidden;
    overflow-wrap: anywhere;
    font-size: 14px;
    line-height: 19px;
    font-weight: 600;
  }
  .art-meta {
    overflow-wrap: anywhere;
    font-size: var(--fs-cap);
    line-height: var(--lh-cap);
    color: var(--ink-3);
  }
  .art-where { color: var(--ink-2); }
  .art-bar { display: flex; align-items: center; gap: var(--s2); margin-bottom: var(--s2); }
  .art-title { flex: 1 1 auto; min-width: 0; margin: 0; font-size: 15px; line-height: 20px; font-weight: 700; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .art-site { flex: 0 0 auto; min-height: 32px; padding: 0 var(--s3); font-size: var(--fs-cap); }
  .art-partial { margin: 0 var(--s1) var(--s2); font-size: var(--fs-cap); line-height: var(--lh-cap); }
  .art-stage { position: relative; height: calc(var(--tg-viewport-stable-height, 100vh) - 132px); min-height: 320px; border-radius: var(--r-card); overflow: hidden; background: var(--surface); border: 1px solid var(--line); }
  /* An artifact's page takes the whole window: the app's header goes, the
     bar above the page is one short line and the page fills the rest.
     Under the dialogs (50 and up), which open over it. */
  html.is-art .app-head { display: none; }
  html.is-art #view-artifact:not([hidden]) { position: fixed; inset: 0; z-index: 10; display: flex; flex-direction: column; padding-block: calc(var(--s2) + var(--safe-top)) calc(var(--s2) + var(--safe-bottom)); padding-inline: max(var(--s2), env(safe-area-inset-left, 0px), env(safe-area-inset-right, 0px)); background: var(--canvas); }
  html.is-art .art-bar { flex: 0 0 auto; }
  html.is-art .art-partial { flex: 0 0 auto; }
  html.is-art .art-stage { flex: 1 1 auto; height: auto; min-height: 0; }
  /* The app's own problem (offline, the sign-in expired) stays in sight
     over the page, whose header is gone. */
  html.is-art #error { position: fixed; z-index: 11; top: calc(var(--s2) + var(--safe-top)); inset-inline: var(--s3); margin: 0; }
  .art-frame { display: block; width: 100%; height: 100%; border: 0; background: #fff; }
  .art-wait { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: var(--s3); padding: var(--s5); text-align: center; background: var(--surface); }
  .art-wait-text { margin: 0; font-size: var(--fs-sm); line-height: var(--lh-sm); color: var(--ink-2); }
  .art-spin { width: 32px; height: 32px; border-radius: 50%; border: 3px solid var(--fill); border-top-color: var(--accent); animation: spin 0.9s linear infinite; }
  .art-wait.is-error .art-spin { display: none; }
  #art-note.is-loading::before { content: ""; display: inline-block; width: 12px; height: 12px; margin-inline-end: 8px; vertical-align: -1px; border-radius: 50%; border: 2px solid var(--fill); border-top-color: var(--accent); animation: spin 0.9s linear infinite; }
  .pick { display: flex; align-items: center; gap: var(--s3); min-height: 52px; padding: var(--s2) 14px; cursor: pointer; }
  .pick + .pick { border-top: 1px solid var(--line); }
  .pick input { flex: 0 0 auto; width: 20px; height: 20px; margin: 0; accent-color: var(--accent); }
  .pick-text { flex: 1 1 auto; min-width: 0; }
  .pick-all .shelf-label { color: var(--accent); }
  /* A long checklist: a search field, then a box of its own that scrolls
     (rows drawn only near sight, each PICK_ROW_H tall). */
  .pick-search {
    display: block;
    width: 100%;
    min-height: 44px;
    padding: 0 14px;
    border: 0;
    border-bottom: 1px solid var(--line);
    font: 400 15px/20px var(--font);
    color: var(--ink);
    background: var(--surface);
    -webkit-appearance: none;
    appearance: none;
  }
  .pick-search:focus { outline: none; box-shadow: inset 0 0 0 2px var(--accent); }
  .pick-search::placeholder { color: var(--ink-3); }
  .pick-all { border-bottom: 1px solid var(--line); }
  /* At either end of the box, the scroll goes on to the page (as a
     browser does), so no overscroll-behavior here. */
  .pick-box { position: relative; overflow-y: auto; -webkit-overflow-scrolling: touch; }
  .pick-box .pick-v { position: absolute; inset-inline: 0; height: 52px; min-height: 0; box-sizing: border-box; }
  .pick-box .pick-v + .pick-v { border-top: 0; }
  .pick-box .pick-v:not([aria-posinset="1"]) { box-shadow: inset 0 1px 0 var(--line); }
  .pick-spacer { width: 1px; }
  .pick-none, .pick-count { margin: 0; padding: var(--s2) 14px; font-size: var(--fs-cap); line-height: var(--lh-cap); color: var(--ink-3); }
  .pick-count { border-top: 1px solid var(--line); color: var(--accent); font-weight: 600; }
  .share-go { margin-top: var(--s4); }
  .access-what { font-weight: 600; color: var(--ink); overflow-wrap: anywhere; }
  .access-row { gap: var(--s3); }
  /* A switch: on is the accent, the knob slides to the end (scoped to the
     row, so the list's checkbox size does not apply). */
  .access-row .access-switch {
    position: relative;
    flex: 0 0 auto;
    width: 46px;
    height: 28px;
    margin: 0;
    border-radius: 14px;
    background: var(--line);
    cursor: pointer;
    -webkit-appearance: none;
    appearance: none;
    transition: background var(--t-base) var(--ease);
  }
  .access-row .access-switch::after {
    content: "";
    position: absolute;
    top: 3px;
    inset-inline-start: 3px;
    width: 22px;
    height: 22px;
    border-radius: 50%;
    background: #fff;
    box-shadow: 0 1px 2px rgba(0, 0, 0, 0.25);
    transition: left var(--t-base) var(--ease), right var(--t-base) var(--ease);
  }
  .access-row .access-switch:checked { background: var(--accent); }
  .access-row .access-switch:checked::after { inset-inline-start: 21px; }
  .access-row .access-switch:disabled { opacity: 0.55; cursor: default; }
  .share-now { display: flex; flex-direction: column; gap: var(--s2); }
  .share-person { border-radius: var(--r-card); background: var(--surface); border: 1px solid var(--line); overflow: hidden; }
  .share-person .gone-toggle { padding: 0 14px; color: var(--ink); }
  .share-items { padding: 0 14px var(--s3); border-top: 1px solid var(--line); }
  .share-item { display: flex; align-items: center; gap: var(--s2); min-height: 44px; }
  .share-item + .share-item { border-top: 1px solid var(--line); }
  .share-item-title { flex: 1 1 auto; min-width: 0; font-size: var(--fs-sm); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .share-stop { flex: 0 0 auto; min-height: 32px; padding: 0 var(--s3); border-radius: var(--r-pill); font-size: var(--fs-cap); font-weight: 600; color: var(--danger-ink); background: var(--danger-soft); }
  .share-stop-all { margin-top: var(--s3); }

  /* ---- the usage page (roadmap 8.131) --------------------------------- */
  .usage-card { margin: 0 0 var(--s3); padding: var(--s3) var(--s4); border-radius: var(--r-card); background: var(--surface); border: 1px solid var(--line); }
  .usage-name { margin: 0 0 var(--s2); font-weight: 600; }
  .usage-line { margin: var(--s2) 0 var(--s1); font-size: var(--fs-sm); line-height: var(--lh-sm); }
  .usage-sub { margin: var(--s1) 0 0; font-size: 13px; line-height: 18px; color: var(--ink-3); }
  .usage-retry { margin-top: var(--s3); }
  .ubar { block-size: 8px; border-radius: var(--r-pill); background: var(--meter-track); overflow: hidden; }
  .ubar-fill { block-size: 100%; inline-size: calc(var(--pct, 0) * 1%); border-radius: var(--r-pill); background: var(--accent); }
  /* 90% and over: the amber the page uses for "needs you". */
  .ubar-fill.is-near { background: var(--lamp-need); }
  /* One set of columns for the whole table (rows are subgrids): the
     number columns take what their header and numbers need, the label
     column the rest, so a long header wraps in its own column and never
     runs into the next one. */
  .utable { display: grid; grid-template-columns: minmax(min(7em, 22%), max-content) repeat(4, auto); row-gap: 1px; border-radius: var(--r-card); overflow: hidden; background: var(--line); border: 1px solid var(--line); }
  .utable-row { display: grid; grid-column: 1 / -1; grid-template-columns: minmax(0, 1.4fr) repeat(4, minmax(0, 1fr)); grid-template-columns: subgrid; column-gap: 6px; padding: var(--s2) var(--s3); background: var(--surface); font-size: 13px; line-height: 18px; }
  .utable-head { align-items: end; font-size: 12px; line-height: 15px; color: var(--ink-3); font-weight: 600; }
  .utable-head .utable-num { justify-self: end; width: min-content; max-inline-size: 100%; overflow-wrap: break-word; hyphens: auto; }
  .utable-label { min-width: 0; overflow-wrap: break-word; }
  .utable-num { text-align: end; font-variant-numeric: tabular-nums; }
  /* The 7-day chart: flex rows follow the page's direction, so oldest to
     newest reads right to left in Persian and Arabic. */
  .uchart { margin: 0 0 var(--s2); padding: var(--s3) var(--s3) var(--s2); border-radius: var(--r-card); background: var(--surface); border: 1px solid var(--line); }
  .uchart-plot { display: flex; align-items: flex-end; gap: 2px; border-bottom: 1px solid var(--chart-base); }
  .uchart-col { flex: 1 1 0; min-width: 0; display: flex; flex-direction: column; align-items: center; justify-content: flex-end; }
  .uchart-val { margin-bottom: 4px; font-size: 11px; line-height: 14px; color: var(--ink-2); white-space: nowrap; font-variant-numeric: tabular-nums; }
  .uchart-bar { inline-size: min(24px, 72%); border-radius: 4px 4px 0 0; background: var(--chart-rest); }
  .uchart-bar.is-zero { background: var(--chart-base); }
  .is-today > .uchart-bar { background: var(--accent); }
  .is-today > .uchart-val { color: var(--ink); font-weight: 600; }
  .uchart-days { display: flex; gap: 2px; margin-top: 6px; }
  .uchart-day { flex: 1 1 0; min-width: 0; overflow: hidden; font-size: 11px; line-height: 14px; text-align: center; white-space: nowrap; color: var(--ink-3); }
  .uchart-day.is-today { color: var(--ink); font-weight: 600; }
  .uchart-note { margin-bottom: var(--s3); }

  /* ---- the problem report page ---------------------------------------- */
  .rp-text { min-height: 88px; max-height: 220px; padding: var(--s3) 14px; resize: none; }
  .rp-meta { display: flex; justify-content: space-between; gap: var(--s3); margin: 6px var(--s1) 0; font-size: 13px; line-height: 18px; color: var(--ink-3); }
  .rp-meta .is-over { color: var(--danger-ink); font-weight: 600; }
  .rp-count { font-variant-numeric: tabular-nums; }
  .rp-count.is-near { color: var(--ink-2); }
  /* A notice, not a card: tinted, with the inset bar #error uses. */
  .rp-status { position: relative; margin-top: var(--s4); padding-block: var(--s3); padding-inline: 24px 14px; border-radius: var(--r-ctl); font-size: var(--fs-sm); line-height: var(--lh-sm); color: var(--ink); background: var(--lamp-work-soft); }
  .rp-status::before { content: ""; position: absolute; inset-inline-start: 8px; top: 10px; bottom: 10px; width: 4px; border-radius: 2px; background: var(--accent); }
  .rp-status.is-err { color: var(--danger-ink); background: var(--danger-soft); }
  .rp-status.is-err::before { background: var(--danger-ink); }
  #rp-noerr { margin-bottom: var(--s4); }
  .rp-wait { text-align: center; }
  #rp-body:not([hidden]) + .rp-wait { display: none; }
  #rp-body .disclosures { margin: 0 0 var(--s3); }
  .rp-sub { display: block; font-size: 13px; line-height: 18px; font-weight: 400; color: var(--ink-3); }
  #rp-errors .sect-toggle { min-height: 60px; padding-block: var(--s2); }
  #rp-errors .panel { padding: 0 0 var(--s3); }
  #rp-errors .sect-note { border: 0; padding-bottom: var(--s2); }
  .rp-more { margin: 0; border-radius: 0; border-width: 1px 0 0; }
  .rp-more dd { font-size: 13px; line-height: 18px; font-weight: 500; color: var(--ink-2); }
  /* No inner scroller: the note, the last line, stays readable above Send. */
  .rp-mono { margin: 0; padding: var(--s3) var(--s4); white-space: pre-wrap; overflow-wrap: anywhere; }
  .rp-code { font-family: var(--mono); }
  .rp-foot { margin: var(--s3) var(--s1) 0; font-size: 13px; line-height: 18px; color: var(--ink-3); text-align: center; }
  .rp-result { display: flex; flex-direction: column; align-items: center; gap: var(--s3); padding-top: var(--s6); text-align: center; }
  .rp-result .view-sub { max-width: 320px; margin: 0; }
  .rp-badge { display: grid; place-items: center; width: 56px; height: 56px; border-radius: 50%; color: var(--ink-2); background: var(--surface); border: 1px solid var(--line); }
  .rp-badge .ic { width: 28px; height: 28px; }
  .rp-badge.is-ok { color: var(--on-accent); background: var(--accent); }
  .rp-ref-row { display: flex; flex-wrap: wrap; justify-content: center; align-items: center; gap: var(--s2); max-width: 100%; }
  .rp-ref { min-width: 0; padding: 10px var(--s3); border-radius: var(--r-ctl); font: 500 16px/24px var(--mono); background: var(--surface); border: 1px solid var(--line); user-select: all; -webkit-user-select: all; overflow-wrap: anywhere; }
  #rp-copy { background: var(--surface); border: 1px solid var(--line); }
  #rp-facts .skel { grid-column: 1 / -1; }
  html.has-mainbutton .mb-mirror { display: none; }

  /* ---- the scrim, the confirm dialog ------------------------------- */
  .overlay {
    position: fixed;
    inset: 0;
    z-index: 50;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: var(--s5);
    background: var(--scrim);
    animation: fade-in var(--t-base) ease;
  }
  /* Centred, so the confirm is nowhere near the menu row that opened it. */
  .modal {
    width: 100%;
    max-width: 340px;
    padding: var(--s5) var(--s5) var(--s4);
    border-radius: 26px;
    text-align: center;
    background: var(--surface);
    box-shadow: var(--shadow-sheet);
    animation: sheet-in var(--t-enter) var(--ease);
  }
  .modal-title { margin: 0 0 var(--s2); font-size: 18px; line-height: 24px; font-weight: 700; }
  .modal-body { margin: 0 0 var(--s5); font-size: var(--fs-sm); line-height: var(--lh-sm); color: var(--ink-2); }
  /* A sheet: the same dialog, risen from the bottom edge (the session
     page's model choices and its mode switch confirm). */
  .overlay.is-sheet { align-items: flex-end; padding-inline: 0; padding-block-end: 0; }
  .modal.is-sheet {
    max-width: 560px;
    max-height: calc(100vh - var(--s6));
    overflow-y: auto;
    padding-block-end: calc(var(--s4) + var(--safe-bottom));
    border-end-start-radius: 0;
    border-end-end-radius: 0;
    text-align: start;
    animation: sheet-up var(--t-enter) var(--ease);
  }
  .sheet-list { display: flex; flex-direction: column; gap: var(--s2); margin-bottom: var(--s3); }
  .sheet-choice { display: flex; flex-direction: column; justify-content: center; width: 100%; min-height: 56px; padding: var(--s2) var(--s4); border-radius: var(--r-ctl); text-align: start; background: var(--fill); }
  .sheet-name { font-weight: 600; color: var(--accent); }
  .sheet-hint { font-size: 13px; line-height: 18px; color: var(--ink-3); overflow-wrap: anywhere; }
  .modal-actions { display: flex; gap: 10px; }
  /* Long button words (the running-sessions question): one per row, the
     main answer on top. */
  .modal-actions.is-stacked { flex-direction: column-reverse; }
  .modal-actions.is-stacked .modal-btn { flex: 0 0 auto; padding: var(--s2) var(--s3); }
  .modal-btn {
    flex: 1 1 0;
    min-height: 48px;
    padding: 0 var(--s3);
    border-radius: var(--r-ctl);
    font-weight: 600;
    text-align: center;
    color: var(--ink);
    background: var(--fill);
  }
  .modal-btn.is-danger { color: var(--danger-ink); background: var(--danger-soft); }
  #confirm-ok:not(.is-danger) { color: var(--on-accent); background: var(--accent); }
  .modal-btn:disabled { opacity: 0.45; }

  /* ---- right to left (Persian) -----------------------------------------
     Layout is logical (inline-start/end), so it mirrors on its own. These
     are what logical properties cannot say: which way an icon points, where
     the menu grows from, and tracking, which breaks joined letters. */
  html[dir="rtl"] .chev { transform: scaleX(-1); }
  html[dir="rtl"] .chev.is-open, html[dir="rtl"] .is-open > .chev { transform: rotate(90deg); }
  html[dir="rtl"] .grp-caret::before { transform: rotate(45deg); }
  html[dir="rtl"] .grp.is-open .grp-caret::before { transform: rotate(-45deg); }
  html[dir="rtl"] .icon-btn .ic { transform: scaleX(-1); }
  html[dir="rtl"] .menu { transform-origin: top left; }
  html[dir="rtl"] h1, html[dir="rtl"] .sect-title, html[dir="rtl"] .lamp-num,
  html[dir="rtl"] .pulse-main, html[dir="rtl"] .detail-label { letter-spacing: 0; }

  /* ---- motion: only state moves ---------------------------------------- */
  @keyframes breathe { from { opacity: 0.35; transform: scale(0.94); } to { opacity: 0.8; transform: scale(1.04); } }
  @keyframes beacon { from { opacity: 0.55; } to { opacity: 1; } }
  @keyframes swell { from { transform: scale(0.85); } to { transform: scale(1.15); } }
  @keyframes skel { to { transform: translateX(100%); } }
  @keyframes spin { to { transform: rotate(1turn); } }
  @keyframes view-in { from { opacity: 0; transform: translateY(8px); } }
  @keyframes rise-in { from { opacity: 0; transform: translateY(6px) scale(0.98); } }
  @keyframes sheet-in { from { opacity: 0; transform: translateY(16px) scale(0.98); } }
  @keyframes sheet-up { from { transform: translateY(100%); } }
  @keyframes pop-in { from { opacity: 0; transform: scale(0.94); } }
  @keyframes fade-in { from { opacity: 0; } }

  @media (hover: hover) {
    .tile:hover, .shelf-row:hover, .chip:hover { border-color: color-mix(in srgb, var(--ink) 22%, var(--surface)); }
    .menu-item:hover, .grp-head:hover, .choice:hover, .sect-toggle:hover, .set-row:not(:disabled):hover { background: var(--fill); }
  }

  /* Reduced motion: every loop stops on a state that still reads (a
     steady amber ring, a steady halo), and entries are instant. */
  @media (prefers-reduced-motion: reduce) {
    .lamp-work::after { animation: none; opacity: 0.8; }
    .beacon::before, .beacon-dot { animation: none; opacity: 1; }
    .bead-running { animation: none; transform: none; }
    .skel::after { animation: none; display: none; }
    .lamp-spin::before { animation: none; }
    .updates-check.is-checking .ic { animation: none; }
    .art-spin, #art-note.is-loading::before { animation: none; }
    section:not([hidden]), .is-new, .menu, .modal, .modal.is-sheet, .overlay, .grp-body { animation: none; }
    #notice, .tile, .fab, .primary, .chip, .grp-caret::before, .chev { transition: none; }
    .tile:active, .primary:active, .fab:active, .pill:active, .chip:active,
    .beacon-body:active, .icon-btn:active, .shelf-row:active, .kebab:active { transform: none; }
  }
"""

__all__ = ["CSS"]
