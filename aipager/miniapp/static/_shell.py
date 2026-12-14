"""HTML skeleton for the Mini App page — head, body markup, tail.

Split from the CSS (``_styles.py``) and JS (``_app.py``) purely so each
piece stays under a length a human can review in one screen; assembled
back into one page by ``static/__init__.py``. See design.md Decision 4
for why this is a plain ``.py`` split (no packaging change) rather than
real ``.html``/``.css``/``.js`` files.
"""

from __future__ import annotations

# Where the page loads Telegram's SDK from. The daemon serves it at
# SDK_SRC_SELF when it has a copy (fetched once, cached under the data
# dir — see miniapp/webapp_sdk.py), which is the good case: the page then
# needs exactly ONE reachable host, the one that just delivered it.
# When the daemon has no copy, the page falls back to SDK_SRC_TELEGRAM,
# which is precisely what it did before roadmap 8.18 — so the worst case
# is the old behaviour, never worse. aipager does not redistribute
# Telegram's script, so there is no third option; server.py's
# _handle_index picks between these two per request.
SDK_SRC_SELF = "/telegram-web-app.js"
SDK_SRC_TELEGRAM = "https://telegram.org/js/telegram-web-app.js"

# The only piece of the page that varies. ``.format()`` is safe here and
# nowhere else in this package: this string has no other braces, while
# the CSS and JS below are full of them.
HTML_HEAD_TEMPLATE = """\
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>aipager</title>
<script src="{sdk_src}"></script>
"""


def html_head(sdk_src: str = SDK_SRC_SELF) -> str:
    """The page head with the SDK ``<script>`` pointed at ``sdk_src``."""
    return HTML_HEAD_TEMPLATE.format(sdk_src=sdk_src)


# The default (self-served) head, kept as a module constant because that
# is the import shape the rest of the package and its tests already use.
HTML_HEAD = html_head()

# Markup only - no inline event handlers (onclick="..." etc): every
# listener is wired in _app.py via addEventListener, which keeps the page
# friendly to a strict Content-Security-Policy.
#
# The icons are one inline SVG sprite (line icons on a 24px grid, stroked
# in currentColor), used as <svg><use href="#i-..."></use></svg>. No
# xmlns: inline SVG in HTML does not need one, and the page carries no
# http(s) URL at all. Symbol ids named after a session action (i-stop,
# i-kill, ...) are the action menu's icons. A NON-raw Python string, so it
# must never contain a backslash.
HTML_BODY = """\
<meta name="color-scheme" content="light dark">
</head>
<body>
<svg class="sprite" aria-hidden="true" width="0" height="0" focusable="false">
  <symbol id="i-lantern" viewBox="0 0 24 24"><path d="M10 4.2a2 2 0 0 1 4 0"/><path d="M7.5 7.2h9M8 20.5h8"/><path d="M8.5 7.2l-.8 2.3v8.2c0 1.5 1 2.8 2.5 2.8h3.6c1.5 0 2.5-1.3 2.5-2.8V9.5l-.8-2.3"/><path d="M12 11.2c1.3 1.3 1.9 2.3 1.9 3.3a1.9 1.9 0 0 1-3.8 0c0-1 .6-2 1.9-3.3z"/></symbol>
  <symbol id="i-plus" viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></symbol>
  <symbol id="i-chevron" viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></symbol>
  <symbol id="i-dots" viewBox="0 0 24 24"><circle cx="12" cy="5.5" r="1.7" fill="currentColor" stroke="none"/><circle cx="12" cy="12" r="1.7" fill="currentColor" stroke="none"/><circle cx="12" cy="18.5" r="1.7" fill="currentColor" stroke="none"/></symbol>
  <symbol id="i-chat" viewBox="0 0 24 24"><path d="M20.5 11.5a8.5 8.5 0 0 1-12.4 7.6L3.5 20.5l1.4-4.4A8.5 8.5 0 1 1 20.5 11.5z"/><path d="M8.5 10.5h7M8.5 13.5h4.5"/></symbol>
  <symbol id="i-open" viewBox="0 0 24 24"><path d="M7 17L17 7M9 7h8v8"/></symbol>
  <symbol id="i-people" viewBox="0 0 24 24"><circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0M16 4.8a3.5 3.5 0 0 1 0 6.4M18.5 14.2A6.5 6.5 0 0 1 21.5 20"/></symbol>
  <symbol id="i-lock" viewBox="0 0 24 24"><rect x="5" y="10.5" width="14" height="10" rx="2.5"/><path d="M8 10.5V8a4 4 0 0 1 8 0v2.5M12 14.5v2"/></symbol>
  <symbol id="i-question" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M9.6 9.4a2.5 2.5 0 0 1 4.8 1c0 1.7-2.4 2.1-2.4 3.6"/><circle cx="12" cy="17.2" r="1" fill="currentColor" stroke="none"/></symbol>
  <symbol id="i-stop" viewBox="0 0 24 24"><rect x="6" y="6" width="12" height="12" rx="2.5"/></symbol>
  <symbol id="i-clearqueue" viewBox="0 0 24 24"><path d="M4 6.5h11M4 11.5h8M4 16.5h6"/><path d="M15 14l5 5M20 14l-5 5"/></symbol>
  <symbol id="i-clear" viewBox="0 0 24 24"><path d="M14.5 4.5l5 5-9 9H6l-2.5-2.5a1.5 1.5 0 0 1 0-2.1z"/><path d="M9.5 9.5l5 5M10.5 18.5H20"/></symbol>
  <symbol id="i-compact" viewBox="0 0 24 24"><path d="M4 14h6v6M20 10h-6V4M10 14l-6 6M14 10l6-6"/></symbol>
  <symbol id="i-resume" viewBox="0 0 24 24"><path d="M8 5.8v12.4a1 1 0 0 0 1.5.9l9.6-6.2a1 1 0 0 0 0-1.7L9.5 4.9A1 1 0 0 0 8 5.8z"/></symbol>
  <symbol id="i-rename" viewBox="0 0 24 24"><path d="M4 20h4L19 9a2.8 2.8 0 0 0-4-4L4 16v4zM13.5 6.5l4 4"/></symbol>
  <symbol id="i-kill" viewBox="0 0 24 24"><path d="M12 3.5v8M6.3 7a8 8 0 1 0 11.4 0"/></symbol>
  <symbol id="i-perms" viewBox="0 0 24 24"><path d="M12 3l7 3v5.5c0 4.4-3 8-7 9.5-4-1.5-7-5.1-7-9.5V6z"/><path d="M9 12l2 2 4-4"/></symbol>
  <symbol id="i-bringback" viewBox="0 0 24 24"><path d="M9.5 14.5L4.5 9.5l5-5"/><path d="M4.5 9.5H14a5.5 5.5 0 0 1 0 11h-3"/></symbol>
  <symbol id="i-restart" viewBox="0 0 24 24"><path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3L19.5 9"/><path d="M19.5 4v5h-5"/></symbol>
  <symbol id="i-delete" viewBox="0 0 24 24"><path d="M4 7h16M10 11v6M14 11v6"/><path d="M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12M9 7V4.5A1.5 1.5 0 0 1 10.5 3h3A1.5 1.5 0 0 1 15 4.5V7"/></symbol>
  <symbol id="i-folder" viewBox="0 0 24 24"><path d="M3.5 7.5a2 2 0 0 1 2-2h4l2 2.5h7a2 2 0 0 1 2 2v7.5a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z"/></symbol>
  <symbol id="i-spark" viewBox="0 0 24 24"><path d="M11 3.5l1.8 4.9 4.9 1.8-4.9 1.8L11 16.9l-1.8-4.9-4.9-1.8 4.9-1.8z"/><path d="M18 14.5l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8z"/></symbol>
  <symbol id="i-refresh" viewBox="0 0 24 24"><path d="M4.5 12a7.5 7.5 0 0 1 13-5.1L19.5 9M19.5 4.5V9H15M19.5 12a7.5 7.5 0 0 1-13 5.1L4.5 15M4.5 19.5V15H9"/></symbol>
  <symbol id="i-check" viewBox="0 0 24 24"><path d="M5 12.5l4.5 4.5L19 7.5"/></symbol>
  <symbol id="i-close" viewBox="0 0 24 24"><path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/></symbol>
  <symbol id="i-web" viewBox="0 0 24 24"><rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/><path d="M3.5 9h17"/><circle cx="6.6" cy="6.8" r=".8" fill="currentColor" stroke="none"/><circle cx="9.2" cy="6.8" r=".8" fill="currentColor" stroke="none"/></symbol>
  <symbol id="i-deck" viewBox="0 0 24 24"><rect x="3.5" y="4.5" width="17" height="11.5" rx="2"/><path d="M12 16v3.5M8.5 19.5h7M7.5 12.5l3-3 2.5 2 3.5-3.5"/></symbol>
  <symbol id="i-sheet" viewBox="0 0 24 24"><rect x="4" y="4" width="16" height="16" rx="2.5"/><path d="M4 9.5h16M4 14.8h16M9.8 9.5V20"/></symbol>
  <symbol id="i-design" viewBox="0 0 24 24"><path d="M12 3.5a8.5 8.5 0 1 0 0 17c1.2 0 1.9-.8 1.9-1.8 0-1.2-1.1-1.5-1.1-2.5 0-.9.7-1.6 1.7-1.6h2.2a3.8 3.8 0 0 0 3.8-3.8c0-4.1-3.8-7.3-8.5-7.3z"/><circle cx="7.8" cy="11.2" r="1.1" fill="currentColor" stroke="none"/><circle cx="10.4" cy="7.6" r="1.1" fill="currentColor" stroke="none"/><circle cx="14.8" cy="7.9" r="1.1" fill="currentColor" stroke="none"/></symbol>
  <symbol id="i-page" viewBox="0 0 24 24"><path d="M7 3.5h7l4 4v13H7z"/><path d="M14 3.5v4h4M9.5 12.5h5M9.5 16h5"/></symbol>
  <symbol id="i-gauge" viewBox="0 0 24 24"><path d="M4.5 16.5a7.5 7.5 0 1 1 15 0"/><path d="M12 16.5l3.5-4.5"/></symbol>
</svg>

<header class="app-head">
  <div class="brand">
    <svg class="ic brand-mark" aria-hidden="true"><use href="#i-lantern"></use></svg>
    <div class="brand-text">
      <h1>aipager</h1>
      <div id="daemon-line" class="daemon-line" dir="ltr" data-i18n="ui.shell.loading">Loading…</div>
    </div>
  </div>
  <span id="conn-badge" class="conn conn-live" hidden></span>
</header>

<div id="chat-switch" class="chat-switch" role="group" aria-label="Chat" data-i18n-label="ui.shell.chat_aria" hidden></div>

<nav class="tabbar" id="tabbar" aria-label="Sections" data-i18n-label="ui.shell.sections_aria">
  <button type="button" class="tabbar-btn is-active" id="maintab-sessions"><span class="tabbar-label" data-i18n="ui.tab.sessions">Sessions</span><span id="waiting-badge" class="badge" hidden></span></button>
  <button type="button" class="tabbar-btn" id="maintab-artifacts"><span class="tabbar-label" data-i18n="ui.artifacts.title">Artifacts</span></button>
  <button type="button" class="tabbar-btn" id="maintab-usage"><span class="tabbar-label" data-i18n="ui.tab.usage">Usage</span></button>
  <button type="button" class="tabbar-btn" id="maintab-settings"><span class="tabbar-label" data-i18n="ui.tab.settings">Settings</span></button>
</nav>

<div id="error" role="alert"></div>
<div id="notice" role="status"></div>

<section id="view-grid">
  <div class="pulse-row">
    <div id="grid-totals" class="pulse" aria-live="polite"></div>
    <button type="button" id="new-session-btn" class="fab" aria-label="New session" data-i18n-label="ui.shell.new_session_aria"><svg class="ic" aria-hidden="true"><use href="#i-plus"></use></svg></button>
  </div>
  <div id="needs-you" class="needs-you" hidden>
    <h2 class="sect-title sect-need"><span class="beacon-dot" aria-hidden="true"></span><span data-i18n="ui.grid.needs_you">Needs you</span></h2>
    <div id="needs-you-list" class="beacon-list"></div>
  </div>
  <div id="sessions" class="lanterns"></div>
  <div id="empty-state" class="empty" hidden>
    <div class="empty-lamp" aria-hidden="true"><svg class="ic"><use href="#i-lantern"></use></svg></div>
    <p class="empty-title" data-i18n="ui.empty.title">No sessions yet.</p>
    <p class="empty-text" data-i18n="ui.empty.text">Start one here or send /new in the chat.</p>
    <button type="button" id="empty-new" class="primary"><svg class="ic" aria-hidden="true"><use href="#i-plus"></use></svg><span data-i18n="ui.btn.new_session">New session</span></button>
  </div>
  <div id="gone-wrap" class="shelf" hidden>
    <button type="button" class="gone-toggle" id="gone-toggle" aria-expanded="false"></button>
    <div id="sessions-gone" class="shelf-list" hidden></div>
  </div>
</section>

<section id="view-artifacts" hidden>
  <div id="art-wrap" class="shelf art-wrap">
    <div class="art-head">
      <h2 class="sect-title art-heading"><svg class="ic" aria-hidden="true"><use href="#i-page"></use></svg><span data-i18n="ui.artifacts.title">Artifacts</span></h2>
      <button type="button" id="art-share-btn" class="primary art-share-btn" hidden><svg class="ic" aria-hidden="true"><use href="#i-people"></use></svg><span data-i18n="ui.artifacts.share">Share</span></button>
    </div>
    <p id="art-note" class="sect-note" hidden></p>
    <button type="button" id="art-list-retry" class="updates-again" data-i18n="ui.btn.try_again" hidden>Try again</button>
    <div id="art-list" class="art-grid" hidden></div>
  </div>
</section>

<section id="view-artifact" hidden>
  <div class="art-bar">
    <h2 id="art-title" class="art-title" dir="auto"></h2>
    <button type="button" id="art-site" class="updates-again art-site" data-i18n="ui.artifacts.open_site" hidden>Open on claude.ai</button>
    <button type="button" id="art-more" class="kebab art-more-bar" aria-haspopup="dialog"
            aria-label="Artifact actions" data-i18n-label="ui.artifacts.actions_aria" hidden><svg class="ic" aria-hidden="true"><use href="#i-dots"></use></svg></button>
  </div>
  <p id="art-partial" class="note art-partial" data-i18n="ui.artifacts.partial" hidden>Some parts of this artifact only work on claude.ai.</p>
  <div id="art-stage" class="art-stage">
    <div id="art-wait" class="art-wait" role="status">
      <span class="art-spin" aria-hidden="true"></span>
      <p id="art-loading-text" class="art-wait-text" data-i18n="ui.artifacts.loading">Sit tight, we're loading the artifact.</p>
      <p id="art-slow" class="sect-note" data-i18n="ui.artifacts.slow" hidden>This is taking longer than usual.</p>
      <p id="art-error" class="art-wait-text" hidden></p>
      <button type="button" id="art-retry" class="updates-again" data-i18n="ui.btn.try_again" hidden>Try again</button>
    </div>
  </div>
</section>

<section id="view-share" hidden>
  <div class="view-hero">
    <div>
      <h2 class="view-title" data-i18n="ui.share.title">Share artifacts</h2>
      <p class="view-sub" data-i18n="ui.share.sub">Only you can see your artifacts until you share them.</p>
    </div>
  </div>
  <p id="share-wait" class="sect-note" data-i18n="ui.shell.loading">Loading…</p>
  <div id="share-body" hidden>
    <h3 class="sect-title" data-i18n="ui.share.what">What do you want to share?</h3>
    <div id="share-what" class="shelf-list pick-list"></div>
    <h3 class="sect-title" data-i18n="ui.share.who">Who can see them?</h3>
    <div id="share-who" class="shelf-list pick-list"></div>
    <p id="share-nobody" class="sect-note" data-i18n="ui.share.nobody" hidden>There's nobody to share with yet. People you add to your chats with aipager config show up here.</p>
    <div id="share-status" class="rp-status" role="status" hidden></div>
    <button type="button" class="primary block share-go" id="share-go" data-i18n="ui.artifacts.share" disabled>Share</button>
    <div id="share-now-wrap" hidden>
      <h3 class="sect-title" data-i18n="ui.share.now">Shared now</h3>
      <div id="share-now" class="share-now"></div>
    </div>
  </div>
</section>

<section id="view-access" hidden>
  <div class="view-hero">
    <div>
      <h2 class="view-title" data-i18n="ui.access.title">Who can see it?</h2>
      <p id="access-what" class="view-sub access-what" dir="auto"></p>
    </div>
  </div>
  <p class="sect-note" data-i18n="ui.access.sub">Switch someone on and they see it on the Artifacts tab of their Mini App. Changes apply right away.</p>
  <p id="access-wait" class="sect-note" data-i18n="ui.shell.loading">Loading…</p>
  <div id="access-body" hidden>
    <div id="access-list" class="shelf-list pick-list"></div>
    <p id="access-nobody" class="sect-note" data-i18n="ui.share.nobody" hidden>There's nobody to share with yet. People you add to your chats with aipager config show up here.</p>
    <div id="access-status" class="rp-status" role="status" hidden></div>
  </div>
</section>

<section id="view-new" hidden>
  <div class="view-hero">
    <div>
      <h2 class="view-title" data-i18n="ui.new.title">New session</h2>
      <p class="view-sub" data-i18n="ui.new.sub">Name it, pick a folder, and Claude starts there.</p>
    </div>
  </div>
  <ol class="steps">
    <li class="step">
      <span class="step-num" aria-hidden="true" data-i18n-num="1">1</span>
      <div class="step-head"><label class="step-title" for="new-name" data-i18n="ui.new.name">Name</label></div>
      <input id="new-name" class="field-input" type="text" autocomplete="off" dir="ltr"
             autocapitalize="none" spellcheck="false" placeholder="frontend" maxlength="64">
      <div id="new-name-error" class="field-error" hidden></div>
    </li>
    <li class="step">
      <span class="step-num" aria-hidden="true" data-i18n-num="2">2</span>
      <div class="step-head"><span class="step-title" data-i18n="ui.new.where">Where</span></div>
      <div id="new-cwd-chips" class="chips" hidden></div>
      <div id="new-cwd" class="groups"></div>
    </li>
    <li class="step">
      <span class="step-num" aria-hidden="true" data-i18n-num="3">3</span>
      <div class="step-head"><span class="step-title" data-i18n="ui.model.title">Model</span></div>
      <div id="new-model-chips" class="chips" hidden></div>
      <div id="new-model" class="groups"></div>
    </li>
    <li class="step step-more">
      <span class="step-num" aria-hidden="true">+</span>
      <button type="button" class="disclosure" id="new-advanced-toggle" aria-expanded="false"><span data-i18n="ui.new.more">More options</span><svg class="ic chev" aria-hidden="true"><use href="#i-chevron"></use></svg></button>
      <div id="new-advanced" hidden>
        <div id="new-mode" class="groups"></div>
        <div id="new-effort" class="groups"></div>
        <div id="new-mode-note" class="note" data-i18n="ui.new.full_needs_admin" hidden>Full access mode requires admin.</div>
        <div id="new-prefs" class="groups"></div>
      </div>
    </li>
  </ol>
  <div id="new-summary" class="new-summary"></div>
  <button type="button" class="primary block" id="new-create" data-i18n="ui.btn.start_session">Start session</button>
</section>

<section id="view-report" hidden>
  <div class="view-hero" id="rp-hero">
    <div>
      <h2 class="view-title" data-i18n="ui.report.title">Report a problem</h2>
      <p class="view-sub" data-i18n="ui.report.privacy">It holds versions, counts and places in aipager's code. Never your chats, prompts, names or paths.</p>
    </div>
  </div>
  <div id="rp-form">
    <label class="reveal-label" for="rp-note" data-i18n="ui.report.note_label">Your note (optional)</label>
    <textarea id="rp-note" class="field-input rp-text" rows="3" autocapitalize="sentences"
              placeholder="What were you doing when it went wrong?" data-i18n-placeholder="ui.report.note_placeholder" dir="auto"></textarea>
    <div class="rp-meta"><span id="rp-hint" data-i18n="ui.report.as_written">Sent exactly as written.</span><span id="rp-count" class="rp-count" data-i18n-num="0 / 500">0 / 500</span></div>
    <div id="rp-status" class="rp-status" role="status" hidden></div>
    <h3 class="sect-title" data-i18n="ui.report.what_sent">What gets sent</h3>
    <dl id="rp-facts" class="facts"></dl>
    <div id="rp-body" hidden>
      <h3 class="sect-title" id="rp-err-title" data-i18n="ui.report.errors">Errors</h3>
      <div id="rp-errors" class="groups disclosures rp-list"></div>
      <p id="rp-noerr" class="sect-note" data-i18n="ui.report.no_errors" hidden>No errors recorded lately. The facts above and your note still help.</p>
      <div class="groups disclosures">
        <button type="button" class="sect-toggle" id="rp-more-btn"></button>
        <dl id="rp-more-facts" class="facts rp-more" hidden></dl>
        <button type="button" class="sect-toggle" id="rp-exact-btn"></button>
        <div id="rp-exact-wrap" hidden>
          <p class="sect-note" data-i18n="ui.report.exact_note">This is the exact text that is sent, your note included.</p>
          <pre id="rp-exact" class="diff-body rp-mono" dir="ltr"></pre>
        </div>
      </div>
      <button type="button" class="primary block mb-mirror rp-send" id="rp-send" data-i18n="ui.btn.send_report">Send report</button>
      <p class="rp-foot" data-i18n="ui.report.foot">Nothing is sent until you tap Send report. It goes to the maintainer's error inbox, without your name.</p>
    </div>
    <p class="sect-note rp-wait" data-i18n="ui.report.preparing">Preparing the report...</p>
  </div>
  <div id="rp-result" class="rp-result" hidden>
    <span id="rp-badge" class="rp-badge" aria-hidden="true"></span>
    <h3 class="view-title" id="rp-result-title"></h3>
    <p class="view-sub" id="rp-result-line"></p>
    <div id="rp-ref-row" class="rp-ref-row" hidden>
      <code id="rp-ref" class="rp-ref" dir="ltr"></code>
      <button type="button" class="updates-again" id="rp-copy" data-i18n="ui.btn.copy">Copy</button>
    </div>
    <p id="rp-copy-hint" class="rp-foot" data-i18n="ui.report.copy_hint" hidden>Long-press the reference to copy it.</p>
    <button type="button" class="primary block mb-mirror" id="rp-done" data-i18n="ui.btn.done">Done</button>
  </div>
</section>

<section id="view-usage" hidden>
  <div id="usage-body" class="usage-body" aria-live="polite"></div>
</section>

<!--
  Scrim and confirm dialog. The action MENU is not here: it hangs off the
  kebab in the session header so it stays anchored to the button. Only
  one layer is ever open, so "what does Back close?" has one answer.
-->
<div id="overlay" class="overlay" hidden>
  <div id="confirm-modal" class="modal" role="dialog" aria-modal="true"
       aria-labelledby="confirm-title" hidden>
    <h2 id="confirm-title" class="modal-title"></h2>
    <p id="confirm-body" class="modal-body"></p>
    <!-- A step's own content: the token warning, the per-session report. -->
    <div id="confirm-extra" class="modal-extra" hidden></div>
    <div id="confirm-actions" class="modal-actions">
      <button type="button" id="confirm-cancel" class="modal-btn" data-i18n="ui.btn.cancel">Cancel</button>
      <button type="button" id="confirm-ok" class="modal-btn is-danger"></button>
    </div>
  </div>
</div>

<!--
  Conditional reveals for the new-session form. They live here, outside
  any group, because group hosts are rebuilt on every structural render;
  renderOptionGroup MOVES a reveal under the row that revealed it and
  renderNewForm parks it back here, so typed text and focus survive.
-->
<div id="node-stash" hidden>
  <div id="new-model-reveal" class="reveal">
    <label class="reveal-label" for="new-model-name" data-i18n="ui.new.model_name">Model name</label>
    <input id="new-model-name" class="field-input" type="text" autocomplete="off" dir="ltr"
           autocapitalize="none" spellcheck="false" placeholder="claude-opus-5"
           maxlength="128">
    <div id="new-model-note" class="reveal-note"></div>
  </div>

  <div id="new-folder-reveal" class="reveal">
    <label class="reveal-label" for="new-folder-name" data-i18n="ui.new.folder_name">New folder name</label>
    <div class="prefix-field" dir="ltr">
      <span id="new-folder-prefix" class="prefix-text" dir="ltr"></span>
      <input id="new-folder-name" class="prefix-input" type="text" autocomplete="off" dir="ltr"
             autocapitalize="none" spellcheck="false" placeholder="my-project"
             maxlength="64" enterkeyhint="done">
    </div>
    <button type="button" class="primary block tonal reveal-action" id="new-folder-create"
            data-i18n="ui.new.create_folder">Create folder</button>
    <div id="new-folder-note" class="reveal-note is-live" aria-live="polite"></div>
  </div>
</div>

<section id="view-settings" hidden>
  <div id="updates-block" class="card updates" hidden>
    <div class="updates-head">
      <div class="updates-name">
        <h3 class="card-title" data-i18n="ui.update.title">Updates</h3>
        <div id="updates-version" class="updates-version" dir="ltr" hidden></div>
      </div>
      <button type="button" class="updates-check" id="updates-check" hidden>
        <svg class="ic" aria-hidden="true"><use href="#i-refresh"></use></svg>
        <span id="updates-check-label" data-i18n="ui.btn.check_updates">Check for updates</span>
      </button>
    </div>
    <div id="updates-banner" class="updates-row" hidden></div>
    <div id="updates-lines" class="updates-lines"></div>
    <div id="updates-source" class="updates-small" hidden></div>
    <div id="updates-restart" class="updates-small" hidden></div>
    <div id="updates-summary" class="updates-row" hidden></div>
    <div id="updates-job" class="updates-job" hidden></div>
    <div id="updates-actions" class="updates-actions"></div>
  </div>
  <div id="settings-app-language" class="groups"></div>
  <p class="sect-note" id="settings-app-language-hint" hidden></p>
  <h2 class="sect-title" data-i18n="ui.settings.chat_prefs">Chat preferences</h2>
  <p class="sect-note" id="settings-intro" data-i18n="ui.settings.intro">These apply to every session in this chat.</p>
  <div id="settings-groups" class="groups"></div>
  <div id="settings-readonly" class="note" data-i18n="ui.settings.readonly" hidden>Only an admin can change these.</div>
  <!-- The chat's model and effort for new sessions (/settings -> New
       sessions). The step after a change opens in the confirm dialog. -->
  <div id="settings-ns" hidden>
    <h2 class="sect-title" data-i18n="ui.ns.title">New sessions</h2>
    <p class="sect-note" data-i18n="ui.ns.intro">What a new session in this chat starts with.</p>
    <div id="settings-ns-groups" class="groups"></div>
    <div id="settings-ns-readonly" class="note" data-i18n="ui.settings.readonly" hidden>Only an admin can change these.</div>
  </div>
  <div id="settings-appearance" hidden>
    <h2 class="sect-title" data-i18n="ui.settings.appearance">Appearance</h2>
    <p class="sect-note" data-i18n="ui.settings.appearance_intro">How aipager's buttons look in this chat.</p>
    <div id="settings-appearance-groups" class="groups"></div>
    <div id="settings-appearance-readonly" class="note" data-i18n="ui.settings.readonly" hidden>Only an admin can change these.</div>
  </div>
  <div id="report-block" class="card updates" hidden>
    <div class="card-head">
      <span class="card-icon" aria-hidden="true"><svg class="ic"><use href="#i-question"></use></svg></span>
      <h3 class="card-title" data-i18n="ui.report.title">Report a problem</h3>
    </div>
    <div class="updates-small" data-i18n="ui.report.card_text">Tell the maintainer what went wrong. You see the whole report before anything is sent.</div>
    <div class="updates-actions">
      <button type="button" class="primary" id="report-open" data-i18n="ui.btn.report">Report a problem</button>
    </div>
  </div>
</section>

<section id="view-detail" hidden>
  <div id="detail-header" class="d-head">
    <div id="detail-ring" class="lamp lamp-sm" aria-hidden="true"></div>
    <div class="d-title">
      <!-- The name, and its pencil: tap it to rename here (an inline
           field with Save and Cancel; Escape and Back cancel). -->
      <div class="d-title-row">
        <div id="detail-label" class="detail-label" dir="ltr"></div>
        <button type="button" id="detail-rename-btn" class="d-edit"
                aria-label="Rename" data-i18n-label="ui.btn.action.rename" hidden><svg class="ic" aria-hidden="true"><use href="#i-rename"></use></svg></button>
        <div id="detail-rename" class="d-rename" hidden>
          <input id="detail-rename-input" class="field-input" type="text"
                 autocomplete="off" autocapitalize="none" spellcheck="false"
                 maxlength="64" enterkeyhint="done" aria-describedby="detail-rename-error"
                 aria-label="New name" data-i18n-label="ui.shell.new_name_aria" dir="ltr">
          <button type="button" id="detail-rename-save" class="d-edit d-edit-ok"
                  aria-label="Save" data-i18n-label="ui.btn.save"><svg class="ic" aria-hidden="true"><use href="#i-check"></use></svg></button>
          <button type="button" id="detail-rename-cancel" class="d-edit"
                  aria-label="Cancel" data-i18n-label="ui.btn.cancel"><svg class="ic" aria-hidden="true"><use href="#i-close"></use></svg></button>
        </div>
      </div>
      <div id="detail-rename-error" class="field-error" aria-live="polite" hidden></div>
      <div class="d-state-row">
        <span id="detail-status" class="status"></span>
        <span id="detail-state" class="d-state"></span>
      </div>
      <button type="button" id="detail-quick" class="pill" hidden></button>
    </div>
    <span class="kebab-wrap">
      <button type="button" id="detail-menu-btn" class="kebab"
              aria-haspopup="menu" aria-expanded="false"
              aria-label="Session actions" data-i18n-label="ui.shell.actions_aria" hidden><svg class="ic" aria-hidden="true"><use href="#i-dots"></use></svg></button>
      <div id="action-menu" class="menu" role="menu" hidden></div>
    </span>
  </div>
  <div id="detail-waiting" class="beacon beacon-solo" hidden>
    <div class="beacon-head">
      <span id="detail-waiting-lamp" class="lamp lamp-need lamp-sm" aria-hidden="true"></span>
      <div class="beacon-text">
        <span id="detail-waiting-kind" class="beacon-kicker"></span>
        <p id="detail-waiting-text" class="beacon-summary" dir="auto"></p>
      </div>
    </div>
    <div class="beacon-actions">
      <button type="button" id="detail-answer" class="primary btn-need" hidden><svg class="ic" aria-hidden="true"><use href="#i-chat"></use></svg><span data-i18n="ui.btn.answer_in_chat">Answer in chat</span></button>
    </div>
    <div id="detail-answer-note" class="note" hidden></div>
  </div>
  <button type="button" id="detail-activity" class="activity" hidden></button>

  <h2 class="sect-title" data-i18n="ui.detail.latest_reply">Latest reply</h2>
  <div id="detail-preview" class="preview" dir="auto"></div>

  <!-- What the viewer can change, changed right here (accent coloured):
       the model (a sheet of choices), the effort (six stops) and the
       permission mode (Ask | Auto | Full access). Read-only values are
       plain; a session that is not running shows them off, with why. -->
  <div id="detail-settings" class="set-sect" hidden>
    <h2 class="sect-title" data-i18n="ui.detail.settings">Settings</h2>
    <div class="set-card">
      <button type="button" id="detail-model-row" class="set-row" aria-haspopup="dialog">
        <span class="set-ic" aria-hidden="true"><svg class="ic"><use href="#i-spark"></use></svg></span>
        <span class="set-label" data-i18n="ui.model.title">Model</span>
        <span id="detail-model-value" class="set-value" dir="ltr"></span>
        <svg class="ic chev" aria-hidden="true"><use href="#i-chevron"></use></svg>
      </button>
      <div id="detail-model-note" class="ctl-note" hidden></div>
      <div class="set-block">
        <div class="set-head">
          <span class="set-ic" aria-hidden="true"><svg class="ic"><use href="#i-gauge"></use></svg></span>
          <span id="detail-effort-label" class="set-label" data-i18n="ui.effort.title">Effort</span>
          <span id="detail-effort-value" class="set-value" dir="auto"></span>
        </div>
        <div id="detail-effort" class="effort-steps" role="radiogroup"
             aria-labelledby="detail-effort-label"></div>
        <div class="effort-caps"><span data-i18n="ui.effort.faster">Faster</span><span data-i18n="ui.effort.smarter">Smarter</span></div>
        <div id="detail-effort-note" class="ctl-note" hidden></div>
      </div>
      <div class="set-block">
        <div class="set-head">
          <span class="set-ic" aria-hidden="true"><svg class="ic"><use href="#i-perms"></use></svg></span>
          <span id="detail-mode-label" class="set-label" data-i18n="ui.new.mode_title">Permission mode</span>
        </div>
        <div id="detail-mode" class="mode-seg" role="radiogroup" aria-labelledby="detail-mode-label"></div>
        <p id="detail-mode-help" class="mode-help"></p>
        <div id="detail-mode-note" class="ctl-note" hidden></div>
      </div>
    </div>
    <div id="detail-settings-readonly" class="note" data-i18n="ui.detail.settings_readonly" hidden>Only someone who can prompt this session can change these.</div>
    <div id="detail-settings-note" class="note" hidden></div>
  </div>

  <div id="detail-info" class="info-card">
    <h2 class="sect-title" data-i18n="ui.detail.info">Info</h2>
    <dl id="detail-facts" class="facts"></dl>
  </div>

  <div class="groups disclosures">
    <button type="button" class="sect-toggle" id="tab-diff"></button>
    <div id="panel-diff" class="panel" hidden></div>
    <button type="button" class="sect-toggle" id="tab-timeline"></button>
    <div id="timeline-note" class="sect-note" data-i18n="ui.timeline.note" hidden>The timeline only covers the current daemon run. It isn't saved across restarts, so an older session shows nothing here.</div>
    <div id="panel-timeline" class="panel" hidden></div>
  </div>

  <h2 id="session-settings-title" class="sect-title" data-i18n="ui.detail.session_settings" hidden>Session settings</h2>
  <div id="session-settings-groups" class="groups"></div>
  <div id="session-settings-readonly" class="note" data-i18n="ui.detail.settings_readonly" hidden>Only someone who can prompt this session can change these.</div>
  <button type="button" class="link-btn" id="session-settings-reset" data-i18n="ui.btn.reset_defaults" hidden>Reset to defaults</button>
</section>
"""

HTML_TAIL = """\
</body>
</html>
"""

__all__ = ["HTML_BODY", "HTML_HEAD", "HTML_TAIL"]
