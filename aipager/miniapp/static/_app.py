"""Client-side JS for the Mini App page.

A raw Python string (``r\"\"\"...\"\"\"``) — the JS below uses literal
``\\n``/regex escapes freely, which would otherwise get mangled by
Python's own backslash-escape parsing of a normal string literal.

No framework, no bundler, no external asset beyond Telegram's own
``telegram-web-app.js`` (already loaded in ``_shell.py``) — see
design.md Decision 4. Everything server-controlled that lands in
``innerHTML`` (labels, models, tool text, diff patch content — the last
of which can contain arbitrary file content from the session's working
tree) goes through ``escapeHtml`` first; nothing here trusts session
data to be HTML-safe just because it came from this daemon's own state.
"""

from __future__ import annotations

APP_JS = r"""
(function () {
  var tg = window.Telegram && window.Telegram.WebApp;
  if (tg) { tg.ready(); tg.expand(); }

  // Colours come from Telegram's theme variables except the amber pair,
  // picked by <html data-scheme>. Telegram's header and background are
  // painted in the canvas colour. Feature-checked: older clients lack these.
  function tgAtLeast(version) {
    return !(tg && typeof tg.isVersionAtLeast === "function") || tg.isVersionAtLeast(version);
  }
  function applyScheme() {
    var root = document.documentElement;
    if (root && root.setAttribute) {
      root.setAttribute("data-scheme", tg && tg.colorScheme === "dark" ? "dark" : "light");
    }
    if (!tg || !tgAtLeast("6.1")) { return; }
    try {
      if (typeof tg.setHeaderColor === "function") { tg.setHeaderColor("secondary_bg_color"); }
      if (typeof tg.setBackgroundColor === "function") { tg.setBackgroundColor("secondary_bg_color"); }
    } catch (e) { /* older client */ }
  }
  applyScheme();
  if (tg && typeof tg.onEvent === "function") {
    try { tg.onEvent("themeChanged", applyScheme); } catch (e) { /* older client */ }
  }
  var initData = tg ? tg.initData : "";

  // ---- which chat (roadmap 8.73) ---------------------------------------
  // A person in several chats sees one at a time. chosenScope names it to
  // the server on EVERY call (authHeaders is the only place the page
  // builds request headers); "" until /api/chats has answered, which the
  // server reads as its default chat.
  var chosenScope = "";
  var SCOPE_KEY = "aipager.chat";

  function authHeaders(json) {
    var h = { "X-Telegram-Init-Data": initData };
    if (chosenScope) { h["X-Aipager-Scope"] = chosenScope; }
    if (json) { h["Content-Type"] = "application/json"; }
    return h;
  }

  // The remembered choice is a per-viewer convenience: storage can be
  // missing or throw (private mode, blocked site data), and then the
  // page simply starts on the server's default chat.
  function readSavedScope() {
    try { return window.localStorage.getItem(SCOPE_KEY) || ""; } catch (e) { return ""; }
  }
  function saveScope(scope) {
    try { window.localStorage.setItem(SCOPE_KEY, scope); } catch (e) { /* no storage */ }
  }

  // Poll only while visible; returning forces one immediate poll.
  var POLL_INTERVAL_MS = 2500;

  var authExpired = false;      // 401/403 seen -> stop polling for good;
                                 // retrying a signature that will never
                                 // verify again just wastes battery.
  var consecutiveFailures = 0;
  var lastSuccessAt = null;
  var pollTimer = null;
  var currentView = { type: "grid" };
  // Object.create(null): a session may legitimately be labelled "__proto__"
  // (/new has no character allowlist), and plain-object bracket assignment
  // would hit the prototype setter instead of creating an own property.
  var lastStatuses = Object.create(null);   // label -> status, for haptics
  var lastSessionsByLabel = Object.create(null); // label -> last row, so tickAges re-stamps
                                // age labels between polls without a refetch
  var diffLoadedForLabel = null;
  var lastDetailData = null;   // last /api/sessions/{label} payload
  var lastDiffData = null;     // last /diff payload, for the section header

  function escapeHtml(value) {
    var s = (value === null || value === undefined) ? "" : String(value);
    return s
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function statusClass(s) { return "status status-" + s; }

  // ---- the page's language (multilingual phase 4) ----------------------
  // The page holds keys only. AIPAGER_UI_EN (inlined by static/__init__.py)
  // is every string's English; another language's strings arrive from
  // /api/i18n/<code>.json once the server names one in a `ui` entry. A
  // string that language lacks falls back to its English, never a key.
  var UI_EN = (typeof AIPAGER_UI_EN === "object" && AIPAGER_UI_EN) || {};
  var LANG_KEY = "aipager.lang";
  // Wrapped around a string inserted into a right-to-left sentence, so a
  // name or a path keeps its own direction (written as escapes: the page's
  // source holds no raw direction control).
  var ISOLATE_OPEN = "\u2068";
  var ISOLATE_CLOSE = "\u2069";
  function englishLang() {
    return { code: "en", v: "", rtl: false, digits: null, decimal: ".", group: ",",
             percent: "%", list: ", ", strings: null };
  }
  // A language's catalog (the /api/i18n/<code>.json body) as the page
  // holds it.
  function langFrom(cat, version) {
    var digits = typeof cat.digits === "string" && cat.digits.length === 10 &&
      cat.digits !== "0123456789" ? cat.digits : null;
    return { code: cat.code, v: version, rtl: !!cat.rtl, digits: digits,
             decimal: String(cat.decimal || "."), group: String(cat.group || ","),
             percent: String(cat.percent || "%"),
             list: typeof cat.list === "string" ? cat.list : ", ",
             strings: cat.strings && typeof cat.strings === "object" ? cat.strings : {} };
  }
  var L = englishLang();
  // The link's language (?lang=): the server inlined its catalog as
  // AIPAGER_UI_FIRST and wrote the markup in it, so the first frame is
  // already in it, with no request. Display only: the API still names the
  // viewer's language once the page talks to it, and the page follows.
  var UI_FIRST = (typeof AIPAGER_UI_FIRST === "object" && AIPAGER_UI_FIRST) || null;
  if (UI_FIRST && UI_FIRST.cat && typeof UI_FIRST.cat.code === "string" &&
      UI_FIRST.cat.code !== "en") {
    L = langFrom(UI_FIRST.cat, String(UI_FIRST.v || ""));
  }

  // A number in the page's digits ("1.5" -> "۱٫۵", "45%" -> "۴۵٪" in
  // Persian), in the order aipager/i18n/core.py's Tr._digits uses. Never
  // for a name, a version, a path or code.
  function num(x) {
    var s = String(x);
    if (!L.digits) { return s; }
    var digits = L.digits;
    return s.replace(/\./g, L.decimal).replace(/,/g, L.group).replace(/%/g, L.percent)
      .replace(/[0-9]/g, function (d) { return digits.charAt(Number(d)); });
  }

  // {name} placeholders ({{ and }} are braces). A number goes in through
  // num(), a string as it is (isolated in a right-to-left page); a missing
  // value is "".
  function fill(pattern, params) {
    params = params || {};
    return String(pattern).replace(/\{\{|\}\}|\{([A-Za-z_][A-Za-z0-9_]*)\}/g,
      function (m, name) {
        if (m === "{{") { return "{"; }
        if (m === "}}") { return "}"; }
        var v = params[name];
        if (v === null || v === undefined) { return ""; }
        if (typeof v === "number") { return num(v); }
        return L.rtl ? ISOLATE_OPEN + String(v) + ISOLATE_CLOSE : String(v);
      });
  }

  // The page's own text: the language's string, else its English, else "".
  function t(key, params) {
    var own = L.strings ? L.strings[key] : undefined;
    var pattern = typeof own === "string" ? own : UI_EN[key];
    return typeof pattern === "string" ? fill(pattern, params) : "";
  }

  // A counted string: the language's form for n (its CLDR category), else
  // the English form for n. {n} is the count.
  function tn(key, n, params) {
    var own = L.strings ? L.strings[key] : undefined;
    var form = own && typeof own === "object" ? own[pluralCategory(L.code, n)] : undefined;
    if (typeof form !== "string") {
      var en = UI_EN[key];
      form = en && typeof en === "object"
        ? (pluralCategory("en", n) === "one" ? en.one : en.other) : undefined;
    }
    if (typeof form !== "string") { return ""; }
    var all = { n: n };
    for (var k in params) {
      if (Object.prototype.hasOwnProperty.call(params, k)) { all[k] = params[k]; }
    }
    return fill(form, all);
  }

  // A list in the language's own separator (", " in English).
  function joinList(items) { return items.join(L.list); }

  // Server strings (reasons, details, hints, summaries) can still carry
  // an em dash from text aipager passes through (Claude's summaries, tool
  // text, error details); the page shows a plain hyphen.
  function plain(s) {
    if (s === null || s === undefined) { return ""; }
    return String(s).replace(/ \u2014 /g, " - ").replace(/\u2014/g, "-");
  }

  // One line icon from the page's inline sprite (see _shell.py). Page-owned
  // names only; never server data.
  function icon(name, cls) {
    return '<svg class="ic' + (cls ? " " + cls : "") + '" aria-hidden="true">' +
      '<use href="#i-' + name + '"></use></svg>';
  }

  // ---- connectivity (never a spinner-forever, never a raw fetch error) --

  // Both "New session" buttons open a form that needs the server, so
  // while offline or expired they are hidden (a dead end otherwise), and
  // the "+" steps aside while the empty state offers its own button.
  var unreachable = false;
  var gridEmpty = false;
  function syncNewButtons() {
    document.getElementById("empty-state").hidden = !gridEmpty || unreachable;
    document.getElementById("new-session-btn").hidden = unreachable || gridEmpty;
  }

  var connState = "";   // what the badge says, so a language switch can redraw it
  function setConnState(state) {
    connState = state;
    unreachable = state === "offline" || state === "expired";
    syncNewButtons();
    var badge = document.getElementById("conn-badge");
    var errorEl = document.getElementById("error");
    // Only a problem is worth a badge: while live there is none.
    badge.hidden = state === "live";
    setClass(badge, "conn conn-" + (state === "live" ? "live"
      : state === "reconnecting" ? "reconnecting" : "offline"));
    if (state === "live") {
      setText(badge, t("ui.conn.live"));
      errorEl.style.display = "none";
    } else if (state === "reconnecting") {
      setText(badge, t("ui.conn.reconnecting"));
      errorEl.style.display = "none";
    } else if (state === "offline") {
      clearGridSkeleton();
      badge.textContent = t("ui.conn.offline");
      showFatal(t("ui.conn.unreachable"));
    } else if (state === "expired") {
      clearGridSkeleton();
      badge.textContent = t("ui.conn.expired");
      showFatal(t("ui.conn.session_expired", { command: "/app" }));
    }
  }

  function showFatal(msg) {
    var el = document.getElementById("error");
    el.textContent = msg;
    el.style.display = "block";
  }

  // Transient note that clears itself - used for "not built yet" taps.
  // Deliberately its OWN element, not #error: sharing one would let a
  // 3.5s self-clearing notice wipe a fatal message that must stay put.
  // The concrete case: initData expires after 5 minutes with no refresh
  // path, so any page left open shows the fatal "reopen from /app"; the
  // very next tap on the New-session card would have erased it, leaving
  // the operator with no explanation.
  var noticeTimer = null;
  // kind: "ok", "err", or neutral. The icon is a DOM node, not CSS
  // `content:` (a CSS emoji was once mangled by Python's escapes), and
  // the message goes through textContent so server text is never markup.
  function showNotice(msg, kind) {
    var el = document.getElementById("notice");
    kind = kind === "ok" || kind === "err" ? kind : "info";
    el.textContent = "";
    var icon = document.createElement("span");
    icon.className = "toast-icon";
    icon.textContent = kind === "ok" ? "✓" : kind === "err" ? "!" : "i";
    var body = document.createElement("span");
    body.className = "toast-text";
    body.textContent = msg;
    el.appendChild(icon);
    el.appendChild(body);
    // Reset the kind classes without touching is-visible, so a second
    // notice arriving mid-fade cannot strand the toast in the wrong colour.
    el.classList.remove("toast-ok");
    el.classList.remove("toast-err");
    el.classList.remove("toast-info");
    el.classList.add("toast-" + kind);
    // A class, not inline display: toggling display would kill the fade
    // and bring back the layout shift.
    el.classList.add("is-visible");
    if (noticeTimer) { clearTimeout(noticeTimer); }
    noticeTimer = setTimeout(function () {
      el.classList.remove("is-visible");
      noticeTimer = null;
      // Text clears only after the fade-out.
      setTimeout(function () {
        if (!el.classList.contains("is-visible")) { el.textContent = ""; }
      }, 200);
    }, 3500);
  }

  function apiFetch(path) {
    return fetch(path, { headers: authHeaders() })
      .then(function (res) {
        if (res.status === 401 || res.status === 403) {
          var authErr = new Error("auth");
          authErr.authFailed = true;
          throw authErr;
        }
        if (!res.ok) {
          var httpErr = new Error("HTTP " + res.status);
          httpErr.httpStatus = res.status;
          throw httpErr;
        }
        return res.json();
      });
  }

  // 401/403 cannot succeed on retry (the SDK cannot mint fresh
  // initData), so both are one terminal state. Anything else is
  // transient and keeps polling.
  function handleFetchError(err) {
    // Once expired, the fatal message is the only thing worth showing.
    // Without this, a later non-auth failure (a tunnel 502, a DNS blip)
    // on a fetch that skipped the authExpired gate - loadDiffIfNeeded is
    // one - would route into setConnState and either hide the fatal
    // message ("reconnecting" clears #error) or overwrite it with the
    // wrong explanation ("offline"). Same class as the notice/fatal
    // clobbering fixed above, reached by a narrower path.
    if (authExpired) { return; }
    if (err && err.authFailed) {
      authExpired = true;
      if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
      setConnState("expired");
      return;
    }
    consecutiveFailures += 1;
    if (lastSuccessAt === null) {
      setConnState("offline");
    } else {
      setConnState(consecutiveFailures >= 3 ? "offline" : "reconnecting");
    }
  }

  // ---- haptics ----------------------------------------------------------

  // Every call feature-checked: older Telegram clients lack some of these.
  function haptic(kind, arg) {
    var h = tg && tg.HapticFeedback;
    if (!h) { return; }
    try {
      if (kind === "impact" && typeof h.impactOccurred === "function") {
        h.impactOccurred(arg);
      } else if (kind === "select" && typeof h.selectionChanged === "function") {
        h.selectionChanged();
      } else if (kind === "notify" && typeof h.notificationOccurred === "function") {
        h.notificationOccurred(arg);
      }
    } catch (e) { /* older client */ }
  }

  function pulseForStatusChanges(sessions) {
    if (!tg || !tg.HapticFeedback) { return; }
    sessions.forEach(function (s) {
      var prev = lastStatuses[s.label];
      if (prev !== undefined && prev !== s.status) {
        try {
          tg.HapticFeedback.notificationOccurred(s.status === "waiting" ? "warning" : "success");
        } catch (e) {
          // Older Telegram client without this API - no-op.
        }
      }
      lastStatuses[s.label] = s.status;
    });
  }

  // ---- grid ---------------------------------------------------------

  // Rows arrive sorted by the server (sessions.sort_for_display).

  // "2m ago", re-rendered on a timer so it ages between polls.
  function formatAge(seconds) {
    if (seconds === null || seconds === undefined) { return ""; }
    if (seconds < 60) { return t("ui.age.seconds", { n: Math.max(0, Math.round(seconds)) }); }
    if (seconds < 3600) { return t("ui.age.minutes", { n: Math.floor(seconds / 60) }); }
    if (seconds < 86400) { return t("ui.age.hours", { n: Math.floor(seconds / 3600) }); }
    return t("ui.age.days", { n: Math.floor(seconds / 86400) });
  }

  // Wall-clock reading for when the last payload arrived, so ticking can
  // add elapsed time to the server's own seconds-ago figure.
  var lastPayloadAt = 0;

  function ageFor(s) {
    if (s.last_active_seconds_ago === null || s.last_active_seconds_ago === undefined) {
      return "";
    }
    var drift = lastPayloadAt ? (Date.now() - lastPayloadAt) / 1000 : 0;
    return formatAge(s.last_active_seconds_ago + drift);
  }

  // ---- the lanterns: keyed rendering ----------------------------------
  // Three label -> node maps: beacons (waiting), tiles (live) and the
  // shelf (finished). A poll writes only what changed, so an unchanged
  // poll touches nothing and a tile never flickers or jumps.

  // Keyed by the status id: the word is shown, the id decides.
  // "tasks" (Claude's turn ended, its background agents still run) is
  // counted as working: the header pill says so, the tile and the state
  // line name how many agents it waits for.
  var STATE_WORDS = {
    busy: "ui.state.busy", idle: "ui.state.idle", waiting: "ui.state.waiting",
    gone: "ui.state.gone", unknown: "ui.state.unknown", background: "ui.state.background",
    tasks: "ui.state.busy"
  };

  function stateWord(status) {
    return STATE_WORDS[status] ? t(STATE_WORDS[status]) : String(status || "");
  }

  // What a "tasks" session waits for, from its agent count (the chat's
  // job_wait.phrase in the page's words): the tile's short word.
  function tasksWord(s) {
    return tn("ui.state.tasks_agents", Number(s.job_agents) || 0);
  }

  // The same for the session page's state line (sentence case).
  function tasksLine(d) {
    return tn("ui.state_line.tasks_agents", Number(d.job_agents) || 0);
  }

  function isWorking(status) { return status === "busy" || status === "tasks"; }

  function money(v) { return num("$" + (Number(v) || 0).toFixed(2)); }

  function pctOf(s) {
    var p = Math.round(Number(s && s.context_pct) || 0);
    return Math.max(0, Math.min(100, p));
  }

  // Each writes only when the value differs.
  function setText(node, text) { if (node.textContent !== text) { node.textContent = text; } }
  function setClass(node, cls) { if (node.className !== cls) { node.className = cls; } }
  function setAttr(node, key, value) {
    if (node.getAttribute(key) !== value) { node.setAttribute(key, value); }
  }
  function setHtml(node, html) { if (node.innerHTML !== html) { node.innerHTML = html; } }

  function make(tag, cls) {
    var node = document.createElement(tag);
    if (cls) { node.className = cls; }
    if (tag === "button") { node.type = "button"; }
    return node;
  }

  // The enter animation plays once, when the node is new. It is a class so
  // a later re-append (a reorder) does not replay it.
  function markNew(node) {
    node.classList.add("is-new");
    node.addEventListener("animationend", function () { node.classList.remove("is-new"); });
  }

  function openFromGrid(label) {
    haptic("impact", "light");
    openDetail(label);
  }

  function buildTile(s) {
    var tile = { el: make("button", "tile"), sig: "" };
    var top = make("span", "tile-top");
    tile.lamp = make("span", "lamp");
    // The ring's number and its percent sign (in the language's sign).
    tile.num = make("span", "lamp-num");
    tile.numText = make("span");
    tile.pct = make("span", "lamp-pct");
    tile.num.appendChild(tile.numText);
    tile.num.appendChild(tile.pct);
    tile.lamp.appendChild(tile.num);
    var side = make("span", "tile-side");
    tile.state = make("span", "tile-state");
    tile.age = make("span", "tile-age");
    tile.age.setAttribute("data-age-for", s.label);
    side.appendChild(tile.state);
    side.appendChild(tile.age);
    top.appendChild(tile.lamp);
    top.appendChild(side);
    // Names, model ids and folders read left to right in any language.
    tile.label = make("span", "tile-label");
    tile.label.setAttribute("dir", "ltr");
    tile.project = make("span", "tile-project");
    tile.project.setAttribute("dir", "auto");
    tile.meta = make("span", "tile-meta");
    tile.meta.setAttribute("dir", "ltr");
    tile.el.appendChild(top);
    tile.el.appendChild(tile.label);
    tile.el.appendChild(tile.project);
    tile.el.appendChild(tile.meta);
    var label = s.label;
    tile.el.addEventListener("click", function () { openFromGrid(label); });
    updateTile(tile, s);
    markNew(tile.el);
    return tile;
  }

  function updateTile(tile, s) {
    var pct = pctOf(s);
    var sig = [s.label, s.status, pct, s.model, s.cost_usd, s.project,
               s.job_agents].join("|");
    if (tile.sig === sig) { return; }
    tile.sig = sig;
    var word = s.status === "tasks" ? tasksWord(s) : stateWord(s.status);
    setClass(tile.el, "tile tile-" + s.status);
    setClass(tile.lamp, "lamp " + (isWorking(s.status) ? "lamp-work" : "lamp-rest"));
    setAttr(tile.lamp, "style", "--pct:" + pct);
    setText(tile.numText, num(pct));
    setText(tile.pct, L.percent);
    setText(tile.state, word);
    setText(tile.label, s.label);
    setText(tile.project, s.project || t("ui.tile.no_folder"));
    // "no folder" is the page's own words: never cut, a folder name may be.
    setClass(tile.project, s.project ? "tile-project" : "tile-project tile-none");
    setText(tile.meta, (s.model ? s.model + " · " : "") + money(s.cost_usd));
    setAttr(tile.el, "aria-label", s.model
      ? t("ui.tile.aria", { session: s.label, state: word, pct: pct, model: s.model,
                            cost: money(s.cost_usd) })
      : t("ui.tile.aria_no_model", { session: s.label, state: word, pct: pct,
                                     cost: money(s.cost_usd) }));
  }

  function buildBeacon(s) {
    var b = { el: make("div", "beacon"), sig: "" };
    var body = make("button", "beacon-body");
    b.lamp = make("span", "lamp lamp-need");
    var text = make("span", "beacon-text");
    var top = make("span", "beacon-top");
    b.label = make("span", "beacon-label");
    b.label.setAttribute("dir", "ltr");
    b.kind = make("span", "kind-chip");
    b.age = make("span", "beacon-age");
    b.age.setAttribute("data-age-for", s.label);
    top.appendChild(b.label);
    top.appendChild(b.kind);
    top.appendChild(b.age);
    b.summary = make("span", "beacon-summary");
    b.summary.setAttribute("dir", "auto");   // Claude's or a tool's own words
    text.appendChild(top);
    text.appendChild(b.summary);
    body.appendChild(b.lamp);
    body.appendChild(text);
    var actions = make("div", "beacon-actions");
    b.answer = make("button", "primary btn-need answer-btn");
    b.answer.innerHTML = icon("chat");
    var answerText = make("span");
    answerText.textContent = t("ui.btn.answer_in_chat");
    b.answer.appendChild(answerText);
    b.open = make("button", "icon-btn");
    b.open.innerHTML = icon("open");
    b.open.setAttribute("aria-label", t("ui.beacon.open_aria", { session: s.label }));
    actions.appendChild(b.answer);
    actions.appendChild(b.open);
    b.note = make("div", "note");
    b.note.hidden = true;
    b.el.appendChild(body);
    b.el.appendChild(actions);
    b.el.appendChild(b.note);
    var label = s.label;
    body.addEventListener("click", function () { openFromGrid(label); });
    b.open.addEventListener("click", function () { openFromGrid(label); });
    b.answer.addEventListener("click", function () { answerPrompt(label); });
    updateBeacon(b, s);
    markNew(b.el);
    return b;
  }

  function updateBeacon(b, s) {
    var sig = [s.label, s.waiting_kind, s.waiting_summary, gridCanAct ? 1 : 0].join("|");
    if (b.sig === sig) { return; }
    b.sig = sig;
    var question = s.waiting_kind === "question";
    var peer = s.waiting_kind === "peer_message";
    setHtml(b.lamp, icon(question ? "question" : "lock"));
    setText(b.label, s.label);
    setText(b.kind, t(question ? "ui.kind.question"
      : peer ? "ui.kind.peer_message" : "ui.kind.permission"));
    setText(b.summary, plain(s.waiting_summary) ||
      t(question ? "ui.beacon.asking"
        : peer ? "ui.beacon.peer_message" : "ui.beacon.wants_tool"));
    b.answer.disabled = !gridCanAct || !!answering[s.label];
    setText(b.note, gridCanAct ? "" : t(NO_ANSWER_TEXT));
    b.note.hidden = gridCanAct;
  }

  function buildShelfRow(s) {
    var r = { el: make("button", "shelf-row"), sig: "" };
    r.lamp = make("span", "lamp lamp-out lamp-sm");
    r.lamp.innerHTML = icon("lantern");
    var text = make("span", "shelf-text");
    r.label = make("span", "shelf-label");
    r.label.setAttribute("dir", "ltr");
    r.meta = make("span", "shelf-meta");
    r.meta.setAttribute("dir", "auto");   // folder and model, or a state word
    text.appendChild(r.label);
    text.appendChild(r.meta);
    r.age = make("span", "shelf-age");
    r.age.setAttribute("data-age-for", s.label);
    r.el.appendChild(r.lamp);
    r.el.appendChild(text);
    r.el.appendChild(r.age);
    var label = s.label;
    r.el.addEventListener("click", function () { openFromGrid(label); });
    updateShelfRow(r, s);
    return r;
  }

  function updateShelfRow(r, s) {
    var sig = [s.label, s.project, s.model, s.cost_usd].join("|");
    if (r.sig === sig) { return; }
    r.sig = sig;
    setText(r.label, s.label);
    setText(r.meta, [s.project, s.model, s.cost_usd ? money(s.cost_usd) : ""]
      .filter(function (x) { return !!x; }).join(" · ") || stateWord("gone"));
  }

  // FLIP only when every API exists and reduced motion is off; one
  // requestAnimationFrame per reorder.
  function canFlip(sample) {
    var w = window;
    if (!sample || typeof sample.getBoundingClientRect !== "function") { return false; }
    if (typeof w.requestAnimationFrame !== "function" || typeof w.matchMedia !== "function") {
      return false;
    }
    try {
      return !w.matchMedia("(prefers-reduced-motion: reduce)").matches;
    } catch (e) {
      return false;
    }
  }

  function sameOrder(host, nodes) {
    var kids = host.children;
    if (!kids || kids.length !== nodes.length) { return false; }
    for (var i = 0; i < nodes.length; i++) {
      if (kids[i] !== nodes[i]) { return false; }
    }
    return true;
  }

  function placeChildren(host, nodes, animate) {
    if (sameOrder(host, nodes)) { return; }
    var flip = animate && canFlip(nodes[0]);
    var before = [];
    if (flip) {
      nodes.forEach(function (n) {
        before.push(n.parentNode === host ? n.getBoundingClientRect() : null);
      });
    }
    nodes.forEach(function (n) { host.appendChild(n); });
    if (!flip) { return; }
    var moved = [];
    nodes.forEach(function (n, i) {
      var a = before[i];
      if (!a) { return; }
      var b = n.getBoundingClientRect();
      var dx = a.left - b.left;
      var dy = a.top - b.top;
      if (!dx && !dy) { return; }
      n.style.transition = "none";
      n.style.transform = "translate(" + dx + "px, " + dy + "px)";
      moved.push(n);
    });
    if (!moved.length) { return; }
    moved[0].getBoundingClientRect();     // commit the inverted positions
    window.requestAnimationFrame(function () {
      moved.forEach(function (n) {
        n.style.transition = "";
        n.style.transform = "";
      });
    });
  }

  // Update what exists, build what is new, drop what left, then fix the
  // order (only if it actually changed).
  function syncBucket(host, map, rows, build, update, animate) {
    var keep = Object.create(null);
    var nodes = [];
    rows.forEach(function (s) {
      keep[s.label] = true;
      var item = map[s.label];
      if (item) { update(item, s); } else { item = map[s.label] = build(s); }
      setText(item.age, ageFor(s));
      nodes.push(item.el);
    });
    Object.keys(map).forEach(function (label) {
      if (keep[label]) { return; }
      var node = map[label].el;
      if (node.parentNode) { node.parentNode.removeChild(node); }
      delete map[label];
    });
    placeChildren(host, nodes, animate);
  }

  // "1 needs you, 2 working" over "$4.21 spent · 2 finished".
  function renderPulse(sessions, totals) {
    var host = document.getElementById("grid-totals");
    var count = { waiting: 0, busy: 0, idle: 0, background: 0, other: 0 };
    sessions.forEach(function (s) {
      if (s.status === "gone") { return; }
      // Waiting for its own background work counts as working.
      var st = s.status === "tasks" ? "busy" : s.status;
      if (count[st] !== undefined && st !== "other") { count[st] += 1; } else { count.other += 1; }
    });
    var clauses = [];
    if (count.waiting) { clauses.push(["pulse-need", tn("ui.pulse.need", count.waiting)]); }
    if (count.busy) { clauses.push(["pulse-work", tn("ui.pulse.working", count.busy)]); }
    if (count.idle) { clauses.push(["pulse-rest", tn("ui.pulse.resting", count.idle)]); }
    if (count.background) { clauses.push(["pulse-rest", tn("ui.pulse.background", count.background)]); }
    if (count.other) { clauses.push(["pulse-rest", tn("ui.pulse.unknown", count.other)]); }
    if (!clauses.length) {
      clauses.push(["pulse-rest", sessions.length ? t("ui.pulse.all_quiet") : ""]);
    }
    var sub = [t("ui.pulse.spent", { cost: money(totals.cost_usd) })];
    if (totals.gone) { sub.push(tn("ui.pulse.finished", totals.gone)); }
    var key = JSON.stringify([clauses, sub, sessions.length]);
    if (host.getAttribute("data-key") === key) { return; }
    host.setAttribute("data-key", key);
    host.innerHTML = "";
    if (!sessions.length) { return; }
    var main = make("span", "pulse-main");
    clauses.forEach(function (c, i) {
      if (i) {
        var sep = make("span");
        sep.textContent = L.list;
        main.appendChild(sep);
      }
      var part = make("span", c[0]);
      part.textContent = c[1];
      main.appendChild(part);
    });
    var line = make("span", "pulse-sub");
    line.textContent = sub.join(" · ");
    host.appendChild(main);
    host.appendChild(line);
  }

  var goneCollapsed = true;
  var lastGridData = null;   // so the gone-toggle can re-render without a fetch
  var gridSig = null;        // what the grid on screen was built from
  var gridCanAct = true;     // may this caller answer prompts (GET /api/sessions can_act)
  var gridSkeleton = false;  // the first-load placeholders are up
  var tileMap = Object.create(null);
  var beaconMap = Object.create(null);
  var shelfMap = Object.create(null);

  // Everything the grid shows except the ages, which tickAges re-stamps,
  // and the uptime, which only the daemon line shows.
  function gridSignature(data) {
    var rows = (data.sessions || []).map(function (s) {
      return [s.label, s.status, s.waiting_kind, s.waiting_summary, s.model,
              pctOf(s), s.cost_usd, s.project, s.job_agents].join("|");
    });
    var t = data.totals || {};
    return JSON.stringify([rows, t.cost_usd, data.can_act === false, goneCollapsed]);
  }

  function showGridSkeleton() {
    var host = document.getElementById("sessions");
    host.innerHTML = "";
    // Shaped like a tile: a ring, a name, a caption.
    for (var i = 0; i < 4; i++) {
      var tile = make("div", "skel skel-tile");
      tile.appendChild(make("span", "skel-ring"));
      tile.appendChild(make("span", "skel-bar w70"));
      tile.appendChild(make("span", "skel-bar w40"));
      host.appendChild(tile);
    }
    skeleton(document.getElementById("grid-totals"), 1);
    gridSkeleton = true;
  }

  // A first load that fails leaves nothing to wait for: drop the shapes.
  function clearGridSkeleton() {
    if (!gridSkeleton) { return; }
    document.getElementById("sessions").innerHTML = "";
    document.getElementById("grid-totals").innerHTML = "";
    document.getElementById("daemon-line").textContent = "";
    gridSkeleton = false;
  }

  function renderGrid(data) {
    lastGridData = data;
    var d = data.daemon || {};
    var daemonLine = document.getElementById("daemon-line");
    setAttr(daemonLine, "dir", "ltr");   // a bot name and a version
    setText(daemonLine,
      "@" + (d.bot_username || "?") + " · v" + (d.version || "?") + " · " +
      t("ui.daemon.uptime", { n: Math.floor((d.uptime_seconds || 0) / 60) }));

    var sessions = data.sessions || [];
    var totals = data.totals || {};
    lastPayloadAt = Date.now();
    lastSessionsByLabel = Object.create(null);
    sessions.forEach(function (s) { lastSessionsByLabel[s.label] = s; });
    pulseForStatusChanges(sessions);

    var sig = gridSignature(data);
    if (sig === gridSig) { return; }     // nothing on screen would change
    gridSig = sig;
    gridCanAct = data.can_act !== false;

    if (gridSkeleton) {
      document.getElementById("sessions").innerHTML = "";
      gridSkeleton = false;
    }

    // Waiting count rides the Sessions tab so the one state that costs
    // the operator time is visible without reading the grid.
    var badge = document.getElementById("waiting-badge");
    if (totals.waiting) {
      setText(badge, num(totals.waiting));
      badge.hidden = false;
    } else {
      badge.hidden = true;
    }
    renderPulse(sessions, totals);

    var waiting = [];
    var live = [];
    var gone = [];
    sessions.forEach(function (s) {
      if (s.status === "waiting") { waiting.push(s); } else if (s.status === "gone") { gone.push(s); } else { live.push(s); }
    });

    syncBucket(document.getElementById("needs-you-list"), beaconMap, waiting,
               buildBeacon, updateBeacon, false);
    document.getElementById("needs-you").hidden = waiting.length === 0;
    syncBucket(document.getElementById("sessions"), tileMap, live,
               buildTile, updateTile, true);
    gridEmpty = sessions.length === 0;
    syncNewButtons();

    var wrap = document.getElementById("gone-wrap");
    var goneEl = document.getElementById("sessions-gone");
    var toggle = document.getElementById("gone-toggle");
    wrap.hidden = gone.length === 0;
    syncBucket(goneEl, shelfMap, gone, buildShelfRow, updateShelfRow, false);
    if (gone.length) {
      setDisclosure(toggle, tn("ui.grid.finished_n", gone.length), !goneCollapsed);
      goneEl.hidden = goneCollapsed;
    }
  }

  // Re-stamp only the age labels.
  function tickAges() {
    var nodes = document.querySelectorAll("[data-age-for]");
    for (var i = 0; i < nodes.length; i++) {
      var s = lastSessionsByLabel[nodes[i].getAttribute("data-age-for")];
      if (s) { setText(nodes[i], ageFor(s)); }
    }
  }

  // ---- Answer in chat (8.31 parity) ------------------------------------
  // Re-sends the pending prompt into the chat through the pinned bar's
  // path. postSessionAction, never apiFetch: a 403 here means "you
  // can't answer prompts", not "your session expired".
  var NO_ANSWER_TEXT = "ui.answer.cannot";
  var answering = Object.create(null);   // label -> a request is in flight

  function waitingCount() {
    var rows = (lastGridData && lastGridData.sessions) || [];
    return rows.filter(function (s) { return s.status === "waiting"; }).length;
  }

  function setAnswerBusy(label, busy) {
    syncMainButton();
    var b = beaconMap[label];
    if (b) { b.answer.disabled = busy || !gridCanAct; }
    var detailBtn = document.getElementById("detail-answer");
    if (currentView.label === label) {
      detailBtn.disabled = busy || !(lastDetailData && lastDetailData.answer &&
                                     lastDetailData.answer.available);
    }
  }

  function answerPrompt(label) {
    if (answering[label]) { return; }     // one request per tap, never two
    answering[label] = true;
    setAnswerBusy(label, true);
    var others = waitingCount();
    postSessionAction(label, "answer", "POST").then(function (r) {
      answering[label] = false;
      setAnswerBusy(label, false);
      if (r.status === 200) {
        haptic("notify", "success");
        // The Mini App is a sheet over the chat: closing it shows the
        // prompt just posted, one tap from its buttons. With other
        // sessions still waiting, closing would strand them, so stay.
        if (others <= 1 && tg && typeof tg.close === "function") {
          try { tg.close(); return; } catch (e) { /* stay open */ }
        }
        showNotice(t("ui.answer.sent"), "ok");
        pollTick();
        return;
      }
      if (r.status === 403) {
        showNotice(t(NO_ANSWER_TEXT), "err");
        return;
      }
      showNotice(plain((r.data && r.data.detail) || t("ui.answer.send_failed")), "err");
      pollTick();
    }).catch(function () {
      answering[label] = false;
      setAnswerBusy(label, false);
      showNotice(t("ui.answer.unreachable"), "err");
    });
  }

  // ---- drill-down: timeline ------------------------------------------

  // The clock unit of the session whose timeline is shown (its busy card's).
  var timelineUnit = "s";

  function renderTimelineRow(row) {
    if (row.kind === "commentary") {
      return '<div class="timeline-row timeline-commentary" dir="auto">' +
        escapeHtml(row.text) + '</div>';
    }
    var elapsed = (row.state === "running" && typeof row.elapsed_seconds === "number")
      ? " (" + clockOf(row.elapsed_seconds, timelineUnit) + ")" : "";
    return (
      '<div class="timeline-row timeline-tool state-' + escapeHtml(row.state) + '" dir="ltr">' +
        escapeHtml(row.text) + escapeHtml(elapsed) +
      '</div>'
    );
  }

  function renderTimeline(rows, unit) {
    timelineUnit = unit || "s";
    var panel = document.getElementById("panel-timeline");
    if (!rows || rows.length === 0) {
      panel.innerHTML = '<div class="muted">' + escapeHtml(t("ui.timeline.empty")) + '</div>';
      return;
    }
    // Only auto-scroll if the reader was already at the bottom - never
    // yank the view out from under someone reading an earlier row.
    var wasAtBottom = (panel.scrollTop + panel.clientHeight >= panel.scrollHeight - 4);
    panel.innerHTML = rows.map(renderTimelineRow).join("");
    if (wasAtBottom) { panel.scrollTop = panel.scrollHeight; }
  }

  // ---- session page: each section re-renders only when its slice changed
  var detailSig = Object.create(null);

  function detailChanged(key, value) {
    var sig = JSON.stringify(value === undefined ? null : value);
    if (detailSig[key] === sig) { return false; }
    detailSig[key] = sig;
    return true;
  }

  // clock: port of aipager/clockfmt.py
  // "0:45", "4:10", "1:23:00": m:ss under an hour, h:mm:ss after. At the
  // busy card's unit "m" or "h" (a turn past 10 min) it moves in 30 s
  // steps, as the card does. Line for line the Python one; a test runs
  // both over the same inputs.
  var CLOCK_STEP_SECONDS = 30;
  function clockText(seconds, unit) {
    var value = Number(seconds);
    if (!isFinite(value) || value < 0) { value = 0; }
    var total = Math.floor(value);
    if (unit === "m" || unit === "h") { total -= total % CLOCK_STEP_SECONDS; }
    var hours = Math.floor(total / 3600);
    var rest = total % 3600;
    var minutes = Math.floor(rest / 60);
    var secs = rest % 60;
    var ss = (secs < 10 ? "0" : "") + secs;
    if (hours) { return hours + ":" + (minutes < 10 ? "0" : "") + minutes + ":" + ss; }
    return minutes + ":" + ss;
  }
  // end clock

  // The clock in the page's digits (the port above stays Latin, line for
  // line the Python one).
  function clockOf(seconds, unit) { return num(clockText(seconds, unit)); }

  // plurals: port of aipager/i18n/plurals.py
  // The CLDR plural category of a whole number, line for line the Python
  // rules (a test runs both over the same counts). A negative count is
  // measured by its size; an unknown code follows English.
  function pluralCategory(code, n) {
    n = Math.abs(Math.trunc(Number(n) || 0));
    var mod10 = n % 10;
    var mod100 = n % 100;
    var millions = n !== 0 && n % 1000000 === 0;
    switch (code) {
      case "fa": case "vi":
        return (n === 0 || n === 1) ? "one" : "other";
      case "es": case "it":
        return n === 1 ? "one" : (millions ? "many" : "other");
      case "fr": case "pt-BR":
        return (n === 0 || n === 1) ? "one" : (millions ? "many" : "other");
      case "ru": case "uk":
        if (mod10 === 1 && mod100 !== 11) { return "one"; }
        if (mod10 >= 2 && mod10 <= 4 && !(mod100 >= 12 && mod100 <= 14)) { return "few"; }
        return "many";
      case "ar":
        if (n === 0) { return "zero"; }
        if (n === 1) { return "one"; }
        if (n === 2) { return "two"; }
        if (mod100 >= 3 && mod100 <= 10) { return "few"; }
        if (mod100 >= 11 && mod100 <= 99) { return "many"; }
        return "other";
      case "zh-Hans": case "ko": case "id":
        return "other";
      default:
        return n === 1 ? "one" : "other";
    }
  }
  // end plurals

  // What a session waits on, by its id; an id this page has no word for
  // shows as it is.
  var KIND_WORDS = { permission: "ui.kind_word.permission", question: "ui.kind_word.question",
    peer_message: "ui.kind_word.peer_message" };

  function stateLine(d) {
    if (d.status === "busy") {
      return typeof d.busy_elapsed_seconds === "number"
        ? t("ui.state_line.working_for",
            { clock: clockOf(d.busy_elapsed_seconds, d.busy_elapsed_unit) })
        : t("ui.state_line.working");
    }
    if (d.status === "tasks") { return tasksLine(d); }
    if (d.status === "waiting") {
      return d.waiting_kind
        ? t("ui.state_line.needs_you_kind", {
          kind: KIND_WORDS[d.waiting_kind] ? t(KIND_WORDS[d.waiting_kind]) : d.waiting_kind })
        : t("ui.state_line.needs_you");
    }
    if (d.status === "idle") {
      var age = ageFor(d);
      return age ? t("ui.state_line.resting_since", { age: age }) : t("ui.state_line.resting");
    }
    if (d.status === "gone") { return t("ui.state_line.finished"); }
    if (d.status === "background") { return t("ui.state_line.background"); }
    return t("ui.state_line.unknown");
  }

  // The header lamp: the session's state only, unlit once finished. Its
  // context lives in Info (with a meter), so no number is drawn here.
  function paintRing(status) {
    var ring = document.getElementById("detail-ring");
    var lamp = isWorking(status) ? "lamp-work" : status === "waiting" ? "lamp-need"
      : status === "gone" ? "lamp-out" : "lamp-rest";
    setClass(ring, "lamp lamp-sm " + lamp);
    setAttr(ring, "style", status === "gone" ? "--pct:0" : "--pct:100");
    setHtml(ring, "");
  }

  // A poll repaints the name (hidden while it is being edited) but never
  // the rename field: what the person typed stays.
  function paintHeader(d) {
    setText(document.getElementById("detail-label"), d.label || "");
    var statusEl = document.getElementById("detail-status");
    setClass(statusEl, statusClass(d.status));
    setText(statusEl, stateWord(d.status));
    setText(document.getElementById("detail-state"), stateLine(d));
    paintRing(d.status);
  }

  // Bring it back from Claude Code's background, Stop while Claude works
  // or waits, Resume once finished: the menu's own request, no confirmation.
  function renderQuick(data) {
    var btn = document.getElementById("detail-quick");
    var a = data.actions || {};
    var key = (a.bringback && a.bringback.available) ? "bringback"
      : (a.stop && a.stop.available) ? "stop"
      : (a.resume && a.resume.available) ? "resume" : "";
    btn.hidden = !key;
    if (!key) { return; }
    setAttr(btn, "data-action", key);
    setClass(btn, "pill" + (key === "resume" ? " pill-resume" : ""));
    btn.innerHTML = icon(key);
    var text = make("span");
    text.textContent = t(ACTION_TITLES[key]);
    btn.appendChild(text);
  }

  // The last tool calls as beads: done, failed or running.
  function renderActivity(data) {
    var btn = document.getElementById("detail-activity");
    var tools = (data.timeline || []).filter(function (r) { return r.kind === "tool"; });
    var recent = tools.slice(-8);
    var chips = [];
    if (data.queue_depth) { chips.push(tn("ui.activity.queued", data.queue_depth)); }
    if (data.status === "busy" && typeof data.busy_elapsed_seconds === "number") {
      chips.push(clockOf(data.busy_elapsed_seconds, data.busy_elapsed_unit));
    }
    if (!recent.length && !chips.length) { btn.hidden = true; btn.innerHTML = ""; return; }
    btn.hidden = false;
    btn.innerHTML = "";
    var head = make("span", "act-head");     // spans: a <button> takes phrasing content only
    var title = make("span", "act-title");
    title.textContent = t(recent.length ? "ui.activity.recent" : "ui.activity.title");
    head.appendChild(title);
    var chipRow = make("span", "act-chips");
    chips.forEach(function (c) {
      var chip = make("span", "act-chip");
      chip.textContent = c;
      chipRow.appendChild(chip);
    });
    head.appendChild(chipRow);
    btn.appendChild(head);
    if (!recent.length) { return; }
    var beads = make("span", "beads");
    recent.forEach(function (r) {
      var state = r.state === "failed" ? "failed" : r.state === "running" ? "running" : "done";
      var bead = make("span", "bead bead-" + state);
      bead.setAttribute("title", r.text || "");
      beads.appendChild(bead);
    });
    btn.appendChild(beads);
    var last = recent[recent.length - 1];
    var line = make("span", "act-last");
    var tool = last.text || "";
    line.textContent = last.state === "running"
      ? (typeof last.elapsed_seconds === "number"
        ? t("ui.activity.running_for",
            { tool: tool, clock: clockOf(last.elapsed_seconds, data.busy_elapsed_unit) })
        : t("ui.activity.running", { tool: tool }))
      : last.state === "failed" ? t("ui.activity.failed", { tool: tool }) : tool;
    btn.appendChild(line);
    btn.setAttribute("aria-label", tn("ui.activity.aria", recent.length));
  }

  // The reply with `code` spans; escaped first, so nothing becomes markup.
  function renderPreview(data) {
    var prev = document.getElementById("detail-preview");
    if (data.last_message) {
      setClass(prev, "preview");
      prev.innerHTML = escapeHtml(data.last_message)
        .replace(/`([^`\n]+)`/g, "<code>$1</code>");
    } else {
      setClass(prev, "preview is-empty");
      prev.textContent = t(data.status === "gone"
        ? "ui.preview.nothing_gone" : "ui.preview.nothing_yet");
    }
  }

  function renderDetailData(data) {
    lastDetailData = data;
    paintHeader(data);
    if (detailChanged("quick", data.actions)) { renderQuick(data); }

    // What it is blocked on: the reason the operator opened the page.
    var waitEl = document.getElementById("detail-waiting");
    if (data.status === "waiting") {
      var isQuestion = data.waiting_kind === "question";
      var isPeer = data.waiting_kind === "peer_message";
      document.getElementById("detail-waiting-lamp").innerHTML =
        icon(isQuestion ? "question" : "lock");
      document.getElementById("detail-waiting-kind").textContent =
        t(isQuestion ? "ui.waiting.asking"
          : isPeer ? "ui.waiting.peer_message" : "ui.waiting.permission");
      document.getElementById("detail-waiting-text").textContent = data.waiting_summary
        ? plain(data.waiting_summary)
        : t(isQuestion ? "ui.waiting.question_open"
          : isPeer ? "ui.waiting.peer_open" : "ui.waiting.permission_open");
      var answer = data.answer;
      var answerBtn = document.getElementById("detail-answer");
      var answerNote = document.getElementById("detail-answer-note");
      answerBtn.hidden = !answer;
      answerBtn.disabled = !answer || !answer.available || !!answering[data.label];
      var why = answer && !answer.available ? plain(answer.reason || t(NO_ANSWER_TEXT)) : "";
      answerNote.textContent = why;
      answerNote.hidden = !why;
      waitEl.hidden = false;
    } else {
      waitEl.hidden = true;
    }

    // `facts` is built server-side (sessions.display_facts) and already
    // omits what would be noise - a finished session has no model, cost
    // or context to report, and "0% ctx · $0.00" reads like a fault.
    if (detailChanged("facts", [data.facts, data.status, data.context_pct])) { renderFacts(data); }
    if (detailChanged("preview", [data.last_message, data.status === "gone"])) {
      renderPreview(data);
    }
    if (detailChanged("activity", [data.timeline, data.queue_depth, data.status,
                                   data.busy_elapsed_seconds])) {
      renderActivity(data);
    }

    renderDetailActions(data);     // every poll: it guards an open menu or sheet
    if (detailChanged("rename-btn", [data.label, data.can_act, (data.actions || {}).rename])) {
      renderRenameButton(data);
    }
    // The Settings card: one gated slice per control, so a poll never
    // rebuilds a control (and drops its focus) when nothing changed.
    var gate = [data.label, data.can_act, data.controls_reason];
    if (detailChanged("settings-frame", gate)) { renderSettingsFrame(data); }
    if (settingsView(data) === "on" && data.model_switch) { loadModelChoices(); }
    if (detailChanged("settings-model", gate.concat([data.model, data.model_switch, modelSwitch,
                                                     modelChoices ? modelChoices.length : -1]))) {
      renderModelRow(data);
    }
    if (detailChanged("settings-effort", gate.concat([data.effort, data.effort_switch,
                                                      effortSwitch]))) {
      renderEffortSteps(data);
    }
    // Not the status: a session going busy or idle changes nothing here
    // (the server's offer does), and a rebuild would move the focus.
    if (detailChanged("settings-mode", gate.concat([data.modes,
                                                    (data.actions || {}).perms, data.mode_pending,
                                                    data.mode_label, modeSwitch]))) {
      renderModeControl(data);
    }
    if (detailChanged("timeline", data.timeline)) { renderTimeline(data.timeline, data.busy_elapsed_unit); }
    updateSectionHeaders(data);
    syncMainButton();
  }

  // Info: only what cannot be changed here. Model and mode are in
  // Settings and the working clock in the state line, so no value shows
  // twice; Last active only when the state line carries no age (a
  // resting session's line does).
  var INFO_FACTS = { context: true, cost: true, cwd: true };
  function infoFacts(data) {
    return (data.facts || []).filter(function (f) {
      if (f.id === "last_active") { return data.status !== "idle"; }
      return !!INFO_FACTS[f.id];
    });
  }

  // Facts grid: the folder takes a whole row; an odd one out widens.
  // Decided by the fact's id, never by its (translated) label.
  function renderFacts(data) {
    var facts = infoFacts(data);
    var dl = document.getElementById("detail-facts");
    dl.innerHTML = "";
    document.getElementById("detail-info").hidden = !facts.length;
    var narrow = facts.filter(function (f) { return f.id !== "cwd"; }).length;
    var seen = 0;
    facts.forEach(function (fact) {
      var isDir = fact.id === "cwd";
      if (!isDir) { seen += 1; }
      var wide = isDir || (narrow % 2 === 1 && seen === narrow);
      var cell = document.createElement("div");
      cell.className = "fact" + (wide ? " fact-wide" : "") + (isDir ? " fact-mono" : "");
      cell.setAttribute("data-fact", fact.id);
      var dt = document.createElement("dt");
      dt.textContent = fact.label;
      var dd = document.createElement("dd");
      dd.textContent = fact.value;
      // A folder is a name: left to right in any language.
      if (isDir) { dd.setAttribute("dir", "ltr"); }
      cell.appendChild(dt);
      cell.appendChild(dd);
      if (fact.id === "context") {
        // The number is shown above it: the meter is for the eye only.
        var pct = pctOf(data);
        var bar = make("div", "ubar fact-meter");
        bar.setAttribute("aria-hidden", "true");
        var fill = make("div", "ubar-fill" + (pct >= 90 ? " is-near" : ""));
        fill.setAttribute("style", "--pct:" + pct);
        bar.appendChild(fill);
        cell.appendChild(bar);
      }
      dl.appendChild(cell);
    });
  }

  // ---- running-session model picker (roadmap 8.35) ---------------------
  // Rows come from /api/session-options (the list the chat uses). The
  // server holds the POST open until the statusline reports the new
  // model or gives up: exactly how long "switching…" shows.
  var modelChoices = null;        // [{label, hint}] once fetched
  var modelChoicesLoading = false;
  // {label, previous, text, pending} for the switch in flight, keyed by
  // label so it never paints on another session's page.
  var modelSwitch = null;
  // Keys: the text is looked up when shown, so it follows a language switch.
  var MODEL_SWITCHING_TEXT = "ui.model.switching";
  var MODEL_UNCONFIRMED_TEXT = "ui.model.unconfirmed";

  function loadModelChoices() {
    if (modelChoices || modelChoicesLoading) { return; }
    modelChoicesLoading = true;
    apiFetch("/api/session-options").then(function (data) {
      modelChoices = (data && data.models) || [];
      modelChoicesLoading = false;
      if (lastDetailData) { renderModelRow(lastDetailData); }
    }).catch(function () {
      modelChoicesLoading = false;
    });
  }

  // ---- the Settings card: plain, off or on ------------------------------
  // plain: the viewer cannot prompt this session (values in ink, nothing
  // tappable, the read-only note). off: the session is not live, so every
  // control is disabled with the server's one reason. on: each control
  // follows its own state and says why when it cannot run. The server's
  // rule wins in the same order: a viewer who cannot act is told that.
  function settingsView(data) {
    var plainView = data.can_act === false;
    if (plainView) { return "plain"; }
    return data.controls_reason ? "off" : "on";
  }

  function renderSettingsFrame(data) {
    var card = document.getElementById("detail-settings");
    var view = settingsView(data);
    card.hidden = false;
    setAttr(card, "data-state", view);
    document.getElementById("detail-settings-readonly").hidden = view !== "plain";
    var note = document.getElementById("detail-settings-note");
    var why = view === "off" ? plain(data.controls_reason) : "";
    setText(note, why);
    note.hidden = !why;
  }

  // A control's own state: the frame's, or "off" when this one cannot run.
  function controlState(view, on) {
    return view !== "on" ? view : (on ? "on" : "off");
  }

  function setNote(id, text) {
    var note = document.getElementById(id);
    setText(note, text);
    note.hidden = !text;
  }

  // ---- Model: a row that opens a sheet of choices ------------------------
  function modelSwitchFor(data) {
    var sw = (modelSwitch && modelSwitch.label === data.label) ? modelSwitch : null;
    // An unconfirmed switch settles as soon as a later poll shows the
    // model really changed (the operator answered Claude Code's own
    // confirmation in the terminal, say).
    if (sw && !sw.pending && data.model && data.model !== sw.previous) {
      modelSwitch = null;
      sw = null;
    }
    return sw;
  }

  // The Model row had the focus when it was locked (see renderModelRow).
  var modelFocusHeld = false;

  function renderModelRow(data) {
    var row = document.getElementById("detail-model-row");
    var value = document.getElementById("detail-model-value");
    var view = settingsView(data);
    var state = data.model_switch;
    var sw = modelSwitchFor(data);
    setText(value, sw ? t(sw.text) : (data.model || "-"));
    var on = view === "on" && !!state && !!state.available && !(sw && sw.pending) &&
      !!modelChoices;
    setClass(value, "set-value" + (on ? "" : " is-off"));
    // The row is locked while this page's pick runs: it keeps the focus
    // for the row and gives it back when the row is usable again. A lock
    // from a poll (the session went busy) holds nothing, so the end of a
    // turn never pulls the page back to the row.
    var hadFocus = document.activeElement === row;
    var own = !!(sw && sw.pending);
    row.disabled = !on;
    if (!on) {
      modelFocusHeld = own && (hadFocus || modelFocusHeld);
    } else if (modelFocusHeld) {
      modelFocusHeld = false;
      if (focusLost()) { focusQuietly(row); }
    }
    setAttr(row, "data-state", controlState(view, on));
    setNote("detail-model-note",
            view === "on" && state && !state.available ? plain(state.reason || "") : "");
  }

  // What the sheet was built from: a poll that changes it closes the sheet.
  function modelSheetSig(d) {
    return JSON.stringify([d && d.label, d && d.can_act, d && d.controls_reason,
                           d && d.model_switch]);
  }

  function openModelSheet() {
    var data = lastDetailData;
    var row = document.getElementById("detail-model-row");
    if (!data || row.disabled || !modelChoices) { return; }
    var box = make("div", "sheet-body");
    var list = make("div", "sheet-list");
    list.id = "model-sheet-list";
    modelChoices.forEach(function (m) {
      var choice = make("button", "sheet-choice");
      choice.setAttribute("data-model", m.label);
      var name = make("span", "sheet-name");
      name.setAttribute("dir", "ltr");
      name.textContent = m.label;
      choice.appendChild(name);
      if (m.hint) {
        var hint = make("span", "sheet-hint");
        hint.textContent = plain(m.hint);
        choice.appendChild(hint);
      }
      choice.addEventListener("click", function () {
        closeOverlay();
        switchSessionModel(data.label, m.label, data.model || "");
      });
      list.appendChild(choice);
    });
    box.appendChild(list);
    // The cost is said where the choice is made.
    box.appendChild(warningCallout(["ui.model.warn_body", "ui.model.warn_cheaper"]));
    openConfirm({
      sheet: true, noOk: true, returnFocus: row,
      title: t("ui.model.sheet_title", { session: data.label }),
      node: box
    });
    overlayGuard = { fn: modelSheetSig, sig: modelSheetSig(data) };
  }

  // The in-app warning: a ⚠️ title and one paragraph per sentence (keys).
  function warningCallout(keys) {
    var warn = document.createElement("div");
    warn.className = "callout-warning";
    warn.setAttribute("role", "alert");
    var h = document.createElement("p");
    h.className = "callout-title";
    h.textContent = "⚠️ " + t("ui.warn.title");
    warn.appendChild(h);
    keys.forEach(function (key) {
      var p2 = document.createElement("p");
      p2.textContent = t(key);
      warn.appendChild(p2);
    });
    return warn;
  }

  function switchSessionModel(label, model, previous) {
    modelSwitch = { label: label, previous: previous,
                    text: MODEL_SWITCHING_TEXT, pending: true };
    if (lastDetailData) { renderModelRow(lastDetailData); }
    fetch("/api/sessions/" + encodeURIComponent(label) + "/model", {
      method: "POST",
      headers: authHeaders(true),
      body: JSON.stringify({ model: model })
    }).then(function (res) {
      return res.json().then(function (d) { return { status: res.status, data: d }; });
    }).then(function (r) {
      if (!modelSwitch || modelSwitch.label !== label) { return; }
      if (r.status === 200 && r.data && r.data.status === "switched") {
        modelSwitch = null;
        if (lastDetailData && lastDetailData.label === label) {
          lastDetailData.model = r.data.model;
        }
        showNotice(t(r.data.saved_default ? "ui.model.now_default" : "ui.model.now",
                     { model: r.data.model }), "ok");
      } else if (r.status === 200) {
        modelSwitch = { label: label, previous: previous,
                        text: MODEL_UNCONFIRMED_TEXT, pending: false };
        showNotice(plain((r.data && r.data.detail) || t(MODEL_UNCONFIRMED_TEXT)), "err");
      } else {
        modelSwitch = null;
        showNotice(plain((r.data && r.data.detail) || t("ui.model.failed")), "err");
      }
      if (lastDetailData && lastDetailData.label === label) {
        renderModelRow(lastDetailData);
      }
    }).catch(function () {
      if (modelSwitch && modelSwitch.label === label) { modelSwitch = null; }
      showNotice(t("ui.model.unreachable"), "err");
      if (lastDetailData && lastDetailData.label === label) {
        renderModelRow(lastDetailData);
      }
    });
  }

  // ---- Effort: six stops, Default then low (faster) to max (smarter) ---
  // Level words are Claude Code's and never translated; Default and the
  // two end captions are.
  var EFFORT_LEVELS = ["low", "medium", "high", "xhigh", "max"];
  var EFFORT_STOPS = ["auto"].concat(EFFORT_LEVELS);
  // {label, pending} for the change in flight, keyed by session label.
  var effortSwitch = null;

  function effortShown(level) {
    return (!level || level === "auto") ? t("ui.effort.default") : level;
  }

  // The new-session dropdowns' rows: Default (value "auto") and the five
  // levels.
  function effortOptions() {
    return [{ value: "auto", label: t("ui.effort.default") }].concat(
      EFFORT_LEVELS.map(function (level) {
        var help = level === "low" ? t("ui.effort.faster")
          : (level === "max" ? t("ui.effort.smarter") : "");
        return { value: level, label: level, help: help };
      }));
  }

  // Arrow keys move the focus along a radio row (the page's direction, so
  // right to left in Persian and Arabic); Enter, Space or a tap picks.
  function rovingKeys(e) {
    var key = e && e.key;
    var step = key === "ArrowRight" || key === "ArrowDown" ? 1
      : key === "ArrowLeft" || key === "ArrowUp" ? -1 : 0;
    if (!step) { return; }
    if (document.documentElement.getAttribute("dir") === "rtl" &&
        (key === "ArrowRight" || key === "ArrowLeft")) { step = -step; }
    var kids = Array.prototype.slice.call(this.parentNode.children);
    var at = kids.indexOf(this);
    for (var i = at + step; i >= 0 && i < kids.length; i += step) {
      if (!kids[i].disabled) {
        this.setAttribute("tabindex", "-1");
        kids[i].setAttribute("tabindex", "0");
        try { kids[i].focus(); } catch (err) { /* older webview */ }
        break;
      }
    }
    if (e.preventDefault) { e.preventDefault(); }
  }

  // Which radio in *host* has the focus (by attribute), to give it back
  // after a rebuild.
  function focusedIn(host, attr) {
    var active = document.activeElement;
    return (active && active.parentNode === host) ? active.getAttribute(attr) : null;
  }

  // Nothing holds the keyboard focus (it fell to the page when the
  // control that had it was locked or rebuilt).
  function focusLost() {
    var active = document.activeElement;
    return !active || active === document.body;
  }

  // Give *el* the focus without scrolling the page to it: the operator
  // may be reading elsewhere when a rebuild or a settled pick lands.
  function focusQuietly(el) {
    try { el.focus({ preventScroll: true }); } catch (err) { /* older webview */ }
  }

  // A control locked while this page's own request runs (*own*) cannot
  // keep the focus (a disabled button drops it). {host, value}: the radio
  // to give it back to once it is usable again, unless the focus has
  // moved on meanwhile. A lock from a poll (the session went busy) holds
  // nothing.
  var heldFocus = null;

  function refocus(host, attr, value, own) {
    var held = (heldFocus && heldFocus.host === host) ? heldFocus : null;
    if (value === null && held) {
      if (!focusLost()) { heldFocus = null; return; }
      value = held.value;
    }
    if (value === null) { return; }
    var target = null;
    Array.prototype.slice.call(host.children).forEach(function (b) {
      if (b.getAttribute(attr) === value && !b.disabled) { target = b; }
    });
    if (!target) { heldFocus = own ? { host: host, value: value } : null; return; }
    if (held) { heldFocus = null; }
    focusQuietly(target);
  }

  function renderEffortSteps(data) {
    var host = document.getElementById("detail-effort");
    var view = settingsView(data);
    var state = data.effort_switch;
    var sw = (effortSwitch && effortSwitch.label === data.label) ? effortSwitch : null;
    var on = view === "on" && !!state && !!state.available && !sw;
    var value = document.getElementById("detail-effort-value");
    setText(value, sw ? t("ui.effort.switching") : (data.effort ? effortShown(data.effort) : "-"));
    setClass(value, "set-value" + (on ? "" : " is-off"));
    var had = focusedIn(host, "data-level");
    var current = data.effort || "";
    var at = EFFORT_STOPS.indexOf(current);
    host.innerHTML = "";
    setAttr(host, "data-state", controlState(view, on));
    setAttr(host, "style", "--at:" + at);
    EFFORT_STOPS.forEach(function (level, i) {
      var stop = make("button", "effort-stop" + (at >= 0 && i <= at ? " is-fill" : ""));
      var checked = i === at;
      stop.setAttribute("data-level", level);
      stop.setAttribute("role", "radio");
      stop.setAttribute("aria-checked", checked ? "true" : "false");
      stop.setAttribute("aria-label", effortShown(level));
      stop.setAttribute("tabindex", (checked || (at < 0 && i === 0)) ? "0" : "-1");
      stop.appendChild(make("span", "effort-dot"));
      stop.disabled = !on;
      stop.addEventListener("click", function () {
        if (this.disabled) { return; }
        pickEffort(level);
      });
      stop.addEventListener("keydown", rovingKeys);
      host.appendChild(stop);
    });
    refocus(host, "data-level", had, !!sw);
    setNote("detail-effort-note",
            view === "on" && state && !state.available ? plain(state.reason || "") : "");
  }

  function pickEffort(level) {
    var data = lastDetailData;
    if (!data) { return; }
    if (level === (data.effort || "")) { return; }
    switchSessionEffort(data.label, level);
  }

  function switchSessionEffort(label, level) {
    effortSwitch = { label: label, pending: true };
    if (lastDetailData) { renderEffortSteps(lastDetailData); }
    fetch("/api/sessions/" + encodeURIComponent(label) + "/effort", {
      method: "POST",
      headers: authHeaders(true),
      body: JSON.stringify({ level: level })
    }).then(function (res) {
      return res.json().then(function (d) { return { status: res.status, data: d }; });
    }).then(function (r) {
      if (effortSwitch && effortSwitch.label === label) { effortSwitch = null; }
      var d = r.data || {};
      if (r.status === 200 && lastDetailData && lastDetailData.label === label
          && d.effort !== undefined) {
        lastDetailData.effort = d.effort;
      }
      if (r.status === 200 && (d.status === "switched" || d.status === "downgraded"
                               || d.status === "already")) {
        showNotice(d.saved_default ? t("ui.effort.now_default", { level: d.effort || level })
                                   : plain(d.detail || ""), "ok");
      } else {
        showNotice(plain(d.detail || t("ui.effort.failed")), "err");
      }
      if (lastDetailData && lastDetailData.label === label) {
        renderEffortSteps(lastDetailData);
      }
    }).catch(function () {
      if (effortSwitch && effortSwitch.label === label) { effortSwitch = null; }
      showNotice(t("ui.effort.unreachable"), "err");
      if (lastDetailData && lastDetailData.label === label) {
        renderEffortSteps(lastDetailData);
      }
    });
  }

  // ---- Permissions: Ask | Auto | Full access ----------------------------
  // One button per mode the server offers. A switch the server marks
  // `restarts` (into or out of Full access, or a session that started in
  // it) asks in an in-app sheet first; any other runs at once. Who may
  // pick what is the server's (`modes[i].available/reason` and the perms
  // slot); an option this viewer may not pick is disabled with its reason.
  var MODE_WORDS = { ask: "ui.new.mode_ask", auto: "ui.new.mode_auto",
                     full: "ui.new.mode_full" };
  var MODE_HELP = { ask: "ui.new.mode_ask_help", auto: "ui.new.mode_auto_help",
                    full: "ui.new.mode_full_help" };
  // {label} while a mode switch's request is open.
  var modeSwitch = null;

  function modeEntries(data) {
    var slot = data.actions && data.actions.perms;
    return (data.modes || []).filter(function (m) { return MODE_WORDS[m.id]; })
      .map(function (m) {
        return {
          id: m.id, current: !!m.current, restarts: !!m.restarts,
          available: !!slot && !!slot.available && !!m.available,
          reason: !slot ? "" : (slot.available ? (m.available ? "" : m.reason) : slot.reason)
        };
      });
  }

  function renderModeControl(data) {
    var host = document.getElementById("detail-mode");
    var view = settingsView(data);
    var sending = !!(modeSwitch && modeSwitch.label === data.label);
    var entries = modeEntries(data);
    var had = focusedIn(host, "data-mode");
    var current = null;
    var reasons = [];
    entries.forEach(function (m) { if (m.current) { current = m.id; } });
    host.innerHTML = "";
    setAttr(host, "data-state", controlState(view, !sending && entries.some(function (m) {
      return m.available && !m.current;
    })));
    entries.forEach(function (m, i) {
      var btn = make("button", "mode-seg-btn mode-" + m.id);
      btn.setAttribute("data-mode", m.id);
      btn.setAttribute("role", "radio");
      btn.setAttribute("aria-checked", m.current ? "true" : "false");
      btn.setAttribute("tabindex", (m.current || (!current && i === 0)) ? "0" : "-1");
      if (m.id === "full") { btn.innerHTML = icon("lock"); }
      var word = make("span", "mode-word");
      word.textContent = t(MODE_WORDS[m.id]);
      btn.appendChild(word);
      var usable = view === "on" && !sending && (m.current || m.available);
      btn.disabled = !usable;
      if (view === "on" && !m.current && !m.available) {
        btn.setAttribute("aria-describedby", "detail-mode-note");
        var why = plain(m.reason || "");
        if (why && reasons.indexOf(why) === -1) { reasons.push(why); }
      }
      btn.addEventListener("click", function () {
        if (this.disabled) { return; }
        pickMode(m.id, this);
      });
      btn.addEventListener("keydown", rovingKeys);
      host.appendChild(btn);
    });
    refocus(host, "data-mode", had, sending);
    // The one-line meaning of the mode in force; while a switch waits, or
    // in a mode of Claude Code's own (plan), the server's words for it.
    var help = document.getElementById("detail-mode-help");
    var pending = !!data.mode_pending || !current;
    setText(help, pending ? plain(data.mode_label || "") : t(MODE_HELP[current]));
    setClass(help, "mode-help" + (!pending && current === "full" ? " is-warn" : ""));
    help.hidden = !help.textContent;
    setNote("detail-mode-note", reasons.join(" "));
  }

  function pickMode(id, btn) {
    var data = lastDetailData;
    if (!data) { return; }
    var m = modeEntries(data).filter(function (e) { return e.id === id; })[0];
    if (!m || m.current) { return; }
    if (m.restarts) {
      openModeConfirm(data, m, btn);
      return;
    }
    runModeSwitch(data.label, id);
  }

  // What the confirm was built from: the target's offer and the slot.
  function modeConfirmSig(d, id) {
    var m = d ? modeEntries(d).filter(function (e) { return e.id === id; })[0] : null;
    return JSON.stringify([d && d.label, m && m.available, m && m.restarts,
                           d && d.actions && d.actions.perms]);
  }

  // Into or out of Full access: the session restarts, so it asks first.
  // Waiting for its background agents counts as working: the restart
  // stops them.
  function openModeConfirm(data, m, btn) {
    var busy = isWorking(data.status);
    var label = data.label;
    openConfirm({
      sheet: true, returnFocus: btn,
      title: t((busy ? PERMS_BUSY_TITLES : PERMS_TITLES)[m.id], { session: label }),
      body: t(m.id === "full" ? "ui.confirm.perms_full_body"
        : "ui.confirm.perms_leave_full_body"),
      confirmLabel: t(busy ? "ui.btn.stop_and_switch" : "ui.btn.switch"),
      cancelLabel: t(busy ? "ui.btn.not_now" : "ui.btn.cancel"),
      onConfirm: function () { runModeSwitch(label, m.id); }
    });
    overlayGuard = { fn: function (d) { return modeConfirmSig(d, m.id); },
                     sig: modeConfirmSig(data, m.id) };
  }

  function runModeSwitch(label, mode) {
    modeSwitch = { label: label };
    if (lastDetailData) { renderModeControl(lastDetailData); }
    runDetailAction(label, "perms", mode).then(function () {
      if (modeSwitch && modeSwitch.label === label) { modeSwitch = null; }
      if (lastDetailData && lastDetailData.label === label) {
        renderModeControl(lastDetailData);
      }
    });
  }

  // Section headers are the toggle and say what is inside.
  function updateSectionHeaders(data) {
    var tl = document.getElementById("tab-timeline");
    var rows = (data && data.timeline) ? data.timeline.length : 0;
    setDisclosure(tl, rows ? tn("ui.timeline.title_n", rows) : t("ui.timeline.title_empty"),
                  timelineOpen);

    var note = document.getElementById("timeline-note");
    if (note) {
      // The honest explanation: tool_history/stream_commentary are not
      // persisted, so a restart empties this for every older session.
      // Only while the section is open - collapsed sections must not
      // push the last message off the screen with an explanation.
      note.hidden = !(timelineOpen && rows === 0);
    }
    updateDiffHeader();
  }

  // A disclosure row, with an optional second line; both escaped.
  function setDisclosure(btn, title, open, sub) {
    var html = '<span class="dis-title">' + escapeHtml(title) +
      (sub ? '<span class="rp-sub">' + escapeHtml(sub) + "</span>" : "") + "</span>" +
      icon("chevron", "chev" + (open ? " is-open" : ""));
    if (btn.innerHTML !== html) { btn.innerHTML = html; }
    setAttr(btn, "aria-expanded", open ? "true" : "false");
  }

  function updateDiffHeader() {
    var btn = document.getElementById("tab-diff");
    var title = t("ui.diff.title");
    if (lastDiffData && !lastDiffData.available) {
      title = t("ui.diff.title_none");
    } else if (lastDiffData) {
      var n = (lastDiffData.files || []).length;
      title = n ? tn("ui.diff.title_n", n) : t("ui.diff.title_none");
    }
    setDisclosure(btn, title, diffOpen);
  }

  // ---- per-session settings (design §4 default-vs-override mechanic) --

  // {schema, values, can_edit}, or null before the first fetch.
  var sessionSettingsData = null;
  // Which session sessionSettingsData is *for* - every callback below
  // checks this before touching shared state, so a slow response for a
  // session the operator has already navigated away from can never paint
  // (or, worse, silently roll back) the session on screen now.
  var sessionSettingsLabel = null;
  // Per-field write counter, so a slow PUT that resolves after a newer one
  // cannot roll the field back. Declared here rather than beside its only
  // reader: it was previously declared inside the block that rendered the
  // settings, and a rewrite of that block deleted it - every tap then threw
  // `sessionSaveSeq is not defined` on the first line of the save handler,
  // which aborts the click silently. Nothing repainted, nothing was sent,
  // and the option simply did not respond.
  var sessionSaveSeq = Object.create(null);

  function renderSessionSettings() {
    var root = document.getElementById("session-settings-groups");
    root.innerHTML = "";
    // The heading and the read-only note show only over groups: with none
    // (or while they load) the heading would close the page with nothing
    // under it.
    var title = document.getElementById("session-settings-title");
    var readOnly = document.getElementById("session-settings-readonly");
    title.hidden = true;
    readOnly.hidden = true;
    if (!sessionSettingsData) { return; }
    var canEdit = !!sessionSettingsData.can_edit;

    // The label the LOADED DATA belongs to, not whatever view is current -
    // those can diverge mid-navigation, and a write must target the session
    // whose values are on screen.
    var label = sessionSettingsLabel;
    var anyOverridden = false;
    sessionSettingsData.schema.forEach(function (group) {
      var v = sessionSettingsData.values[group.field] || {};
      if (v.overridden) { anyOverridden = true; }
      renderOptionGroup(root, {
        key: "sess:" + group.field,
        title: group.title,
        options: group.options,
        // Fill = what this session uses; tag = the chat default.
        current: v.effective,
        defaultValue: v.scope_default,
        disabled: !canEdit,
        rerender: renderSessionSettings,
        onPick: function (value) {
          saveSessionPreference(label, group.field, value);
        }
      });
    });

    var hasGroups = root.children.length > 0;
    title.hidden = !hasGroups;
    readOnly.hidden = canEdit || !hasGroups;
    var reset = document.getElementById("session-settings-reset");
    reset.hidden = !(canEdit && anyOverridden);
  }

  function saveSessionPreference(label, field, value) {
    if (!sessionSettingsData) { return; }
    var current = sessionSettingsData.values[field];
    if (current && current.overridden && current.override_value === value) { return; }
    var previous = current;
    var seq = (sessionSaveSeq[field] || 0) + 1;
    sessionSaveSeq[field] = seq;

    // Optimistic, with `previous` kept so a failed write restores the truth.
    sessionSettingsData.values[field] = {
      effective: value,
      scope_default: previous ? previous.scope_default : value,
      override_value: value,
      overridden: true
    };
    renderSessionSettings();

    fetch("/api/sessions/" + encodeURIComponent(label) + "/preferences/" + encodeURIComponent(field), {
      method: "PUT",
      headers: authHeaders(true),
      body: JSON.stringify({ value: value })
    }).then(function (res) {
      if (res.status === 401 || res.status === 403) {
        var authErr = new Error("auth");
        authErr.authFailed = true;
        throw authErr;
      }
      if (!res.ok) { throw new Error("HTTP " + res.status); }
      return res.json();
    }).then(function (data) {
      if (sessionSaveSeq[field] !== seq || sessionSettingsLabel !== label) { return; }
      // Only adopt a well-formed body. Assigning an absent `values` would
      // leave the client with no values object at all, and the next render
      // or tap would throw on it.
      if (!data || !data.values) { return; }
      sessionSettingsData.values = data.values;
      renderSessionSettings();
      showNotice(t("ui.settings.saved"), "ok");
      if (tg && tg.HapticFeedback) {
        try { tg.HapticFeedback.notificationOccurred("success"); } catch (e) { /* old client */ }
      }
    }).catch(function (err) {
      if (err && err.authFailed) {
        handleFetchError(err);
        return;
      }
      if (sessionSaveSeq[field] !== seq || sessionSettingsLabel !== label) { return; }
      sessionSettingsData.values[field] = previous;
      renderSessionSettings();
      showNotice(t("ui.settings.save_failed"), "err");
    });
  }

  // "Reset to default": one DELETE per overridden field. Each is
  // idempotent, so a mid-sequence failure self-heals on the next tap.
  function resetSessionSettings() {
    if (!sessionSettingsData) { return; }
    var label = sessionSettingsLabel;
    var fields = Object.keys(sessionSettingsData.values).filter(function (field) {
      return sessionSettingsData.values[field].overridden;
    });
    if (fields.length === 0) { return; }

    var resetBtn = document.getElementById("session-settings-reset");
    resetBtn.disabled = true;
    var remaining = fields.length;
    var hadError = false;

    fields.forEach(function (field) {
      fetch("/api/sessions/" + encodeURIComponent(label) + "/preferences/" + encodeURIComponent(field), {
        method: "DELETE",
        headers: authHeaders()
      }).then(function (res) {
        if (res.status === 401 || res.status === 403) {
          var authErr = new Error("auth");
          authErr.authFailed = true;
          throw authErr;
        }
        if (!res.ok) { throw new Error("HTTP " + res.status); }
        return res.json();
      }).then(function (data) {
        if (sessionSettingsLabel === label) { sessionSettingsData.values = data.values; }
      }).catch(function (err) {
        hadError = true;
        if (err && err.authFailed) { handleFetchError(err); }
      }).then(function () {
        remaining -= 1;
        if (remaining > 0) { return; }
        if (sessionSettingsLabel !== label) { return; }
        resetBtn.disabled = false;
        renderSessionSettings();
        showNotice(t(hadError ? "ui.settings.reset_failed" : "ui.settings.reset_done"),
                   hadError ? "err" : "ok");
      });
    });
  }

  function loadSessionSettings(label) {
    sessionSettingsLabel = label;
    sessionSettingsData = null;
    renderSessionSettings();
    apiFetch("/api/sessions/" + encodeURIComponent(label) + "/preferences")
      .then(function (data) {
        if (sessionSettingsLabel !== label) { return; }
        sessionSettingsData = data;
        renderSessionSettings();
      })
      .catch(function (err) {
        if (sessionSettingsLabel !== label) { return; }
        handleFetchError(err);
      });
  }

  // ---- drill-down: diff -----------------------------------------------

  // Keyed by the server's reason id.
  var DIFF_REASONS = {
    not_a_git_repo: "ui.diff.reason.not_a_git_repo",
    git_not_installed: "ui.diff.reason.git_not_installed",
    cwd_missing: "ui.diff.reason.cwd_missing",
    no_commits_yet: "ui.diff.reason.no_commits_yet",
    git_error: "ui.diff.reason.git_error"
  };
  // A file's change, keyed by the server's id; an unknown id shows as it is.
  var CHANGE_WORDS = {
    untracked: "ui.diff.change.untracked", deleted: "ui.diff.change.deleted",
    added: "ui.diff.change.added", renamed: "ui.diff.change.renamed",
    modified: "ui.diff.change.modified"
  };

  function renderDiffLine(line) {
    var cls = "diff-context";
    if (line.indexOf("@@") === 0) {
      cls = "diff-hunk";
    } else if (line.indexOf("+") === 0 && line.indexOf("+++") !== 0) {
      cls = "diff-add";
    } else if (line.indexOf("-") === 0 && line.indexOf("---") !== 0) {
      cls = "diff-del";
    }
    return '<div class="diff-line ' + cls + '">' + escapeHtml(line) + '</div>';
  }

  function renderDiffFile(f) {
    var wrap = document.createElement("div");
    wrap.className = "diff-file";

    var header = document.createElement("div");
    header.className = "diff-file-header";
    header.innerHTML =
      '<span dir="ltr">' + escapeHtml(f.path) + '</span>' +
      '<span class="muted">' + escapeHtml(CHANGE_WORDS[f.change_type]
        ? t(CHANGE_WORDS[f.change_type]) : f.change_type) + '</span>';

    var body = document.createElement("div");
    body.className = "diff-body";
    if (f.binary) {
      body.innerHTML = '<div class="diff-binary">' + escapeHtml(t("ui.diff.binary")) + '</div>';
    } else if (!f.patch) {
      body.innerHTML = '<div class="diff-truncated">' +
        escapeHtml(t(f.truncated ? "ui.diff.too_large" : "ui.diff.no_changes")) + '</div>';
    } else {
      body.setAttribute("dir", "ltr");     // a patch reads left to right in any language
      body.innerHTML = f.patch.split("\n").map(renderDiffLine).join("");
    }

    header.addEventListener("click", function () { body.hidden = !body.hidden; });

    wrap.appendChild(header);
    wrap.appendChild(body);
    return wrap;
  }

  function renderDiff(data) {
    lastDiffData = data;
    var panel = document.getElementById("panel-diff");
    if (!data.available) {
      panel.innerHTML = '<div class="diff-truncated">' +
        escapeHtml(t(DIFF_REASONS[data.reason] || "ui.diff.unavailable")) + '</div>';
      return;
    }
    var files = data.files || [];
    if (files.length === 0) {
      // Name the repo. "No changes." alone reads like the viewer failed;
      // "no uncommitted changes in aipager" is a statement about the repo.
      // Belt and braces: only trust the cached detail payload when it is
      // demonstrably for the session on screen.
      var forThisSession = lastDetailData &&
        lastDetailData.label === currentView.label;
      var repo = forThisSession && lastDetailData.cwd
        ? lastDetailData.cwd.split("/").filter(Boolean).pop()
        : "";
      var msg = repo
        ? t("ui.diff.clean_in", { repo: repo })
        : t("ui.diff.clean");
      panel.innerHTML = '<div class="muted">' + escapeHtml(msg) + "</div>";
      return;
    }
    panel.innerHTML = "";
    if (data.files_truncated) {
      var note = document.createElement("div");
      note.className = "diff-truncated";
      note.textContent = t("ui.diff.partial");
      panel.appendChild(note);
    }
    files.forEach(function (f) { panel.appendChild(renderDiffFile(f)); });
  }

  function loadDiffIfNeeded() {
    var label = currentView.label;
    if (diffLoadedForLabel === label) { return; }
    var panel = document.getElementById("panel-diff");
    panel.innerHTML = '<div class="muted">' + escapeHtml(t("ui.diff.loading")) + '</div>';
    apiFetch("/api/sessions/" + encodeURIComponent(label) + "/diff")
      .then(function (data) {
        diffLoadedForLabel = label;
        renderDiff(data);
      })
      .catch(function (err) {
        if (err && err.httpStatus === 404) {
          panel.innerHTML = '<div class="diff-truncated">' + escapeHtml(t("ui.diff.gone")) +
            '</div>';
          return;
        }
        handleFetchError(err);
        panel.innerHTML = '<div class="diff-truncated">' + escapeHtml(t("ui.diff.failed")) +
          '</div>';
      });
  }

  // ---- detail-page write actions -----------------------------------------
  // `data.actions` comes from sessions.session_actions: render exactly
  // the keys given, disable an unavailable one and show its reason.
  // Stop/Resume/Clear-queue/Compact are one tap (recoverable);
  // Clear conversation/Kill/Delete/Perms/Restart go through the centred
  // confirm modal, out of double-tap reach. Rename uses the same modal
  // with a text field.
  var overlayCloser = null;   // set while the menu OR the modal is open
  var confirmAction = null;   // {label, action} awaiting confirmation
  var confirmRun = null;      // or a plain callback (Reset to defaults)
  // A dialog's own answer to Cancel, Back and the backdrop (the running-
  // sessions question: "New sessions only"); null closes the dialog.
  var confirmCancel = null;
  // Confirm runs confirmRun and leaves the dialog open for it to redraw
  // (the running-sessions question steps on to its warning and report).
  var confirmStays = false;
  // What the open menu or sheet was built from: {fn(data), sig}. A poll
  // whose fn(data) differs closes it instead of redrawing under a finger.
  var overlayGuard = null;
  // Where focus goes back when the layer closes (the control that opened
  // a sheet); null is the kebab.
  var overlayReturn = null;

  // Keys, keyed by the action id (the text follows the page's language).
  var ACTION_TITLES = {
    stop: "ui.btn.action.stop", kill: "ui.btn.action.kill", resume: "ui.btn.action.resume",
    delete: "ui.btn.action.delete", clearqueue: "ui.btn.action.clearqueue",
    compact: "ui.btn.action.compact", restart: "ui.btn.action.restart",
    bringback: "ui.btn.action.bringback", clear: "ui.btn.action.clear"
  };
  // Path segment per action; Delete is the DELETE verb on the resource.
  var ACTION_PATHS = {
    stop: "stop", kill: "kill", resume: "resume", delete: "",
    clearqueue: "clearqueue", compact: "compact", perms: "perms",
    restart: "restart", rename: "rename", bringback: "bringback", clear: "clear"
  };
  var ACTION_METHODS = {
    stop: "POST", kill: "POST", resume: "POST", delete: "DELETE",
    clearqueue: "POST", compact: "POST", perms: "POST", restart: "POST",
    rename: "POST", bringback: "POST", clear: "POST"
  };
  var CONFIRM_ACTIONS = { kill: true, delete: true, perms: true, restart: true, clear: true };
  // Mirrors sessions._CANONICAL_ACTION_ORDER: six control items, then
  // five confirm-modal ones; the divider falls between the groups.
  var ACTION_ORDER = [
    "bringback", "stop", "clearqueue", "compact", "resume", "rename",
    "clear", "kill", "perms", "restart", "delete"
  ];
  // The ⋮ menu holds actions only: the name is renamed with its pencil
  // and the mode is switched in the Settings card, where they are shown.
  var MENU_KEYS = ACTION_ORDER.filter(function (k) {
    return k !== "rename" && k !== "perms";
  });
  // The confirm's title for a switch that restarts, by its target.
  var PERMS_TITLES = {
    ask: "ui.confirm.perms_ask", auto: "ui.confirm.perms_auto",
    full: "ui.confirm.perms_full"
  };
  var PERMS_BUSY_TITLES = {
    ask: "ui.confirm.perms_busy_ask", auto: "ui.confirm.perms_busy_auto",
    full: "ui.confirm.perms_busy_full"
  };
  // One close for both layers: only one is ever open.
  function closeOverlay() {
    overlayCloser = null;
    // Reset both pending fields, so no future caller inherits a stale one.
    confirmAction = null;
    confirmRun = null;
    confirmCancel = null;
    confirmStays = false;
    // The running-sessions question lives only in the dialog.
    nsOffer = null;
    overlayGuard = null;
    resetConfirmLayout();
    document.getElementById("overlay").hidden = true;
    document.getElementById("action-menu").hidden = true;
    document.getElementById("confirm-modal").hidden = true;
    syncChrome();
    var kebab = document.getElementById("detail-menu-btn");
    kebab.setAttribute("aria-expanded", "false");
    var back = overlayReturn || kebab;
    overlayReturn = null;
    if (back.focus) { try { back.focus(); } catch (e) { /* older webview */ } }
  }

  // Cancel, Back and the backdrop: the dialog's own answer when it has one.
  function dismissOverlay() {
    if (confirmCancel) { confirmCancel(); return; }
    closeOverlay();
  }

  // The dialog's parts a step may change, back to the plain confirm.
  function resetConfirmLayout() {
    var extra = document.getElementById("confirm-extra");
    extra.innerHTML = "";
    extra.hidden = true;
    document.getElementById("confirm-title").hidden = false;
    var cancel = document.getElementById("confirm-cancel");
    cancel.hidden = false;
    cancel.disabled = false;
    var ok = document.getElementById("confirm-ok");
    ok.hidden = false;
    ok.disabled = false;
    var acts = document.getElementById("confirm-actions");
    acts.hidden = false;
    acts.classList.remove("is-stacked");
    document.getElementById("overlay").classList.remove("is-sheet");
    document.getElementById("confirm-modal").classList.remove("is-sheet");
  }

  // What the menu was built from: a poll that changes the offer closes
  // the menu instead of redrawing it under a finger.
  function actionsSignature(data) {
    if (!data || !data.actions) { return ""; }
    return MENU_KEYS.filter(function (k) { return data.actions[k]; })
      .map(function (k) {
        return k + ":" + (data.actions[k].available ? "1" : "0");
      }).join(",") + "|" + (data.label || "");
  }

  function postSessionAction(label, action, method, body) {
    var path = "/api/sessions/" + encodeURIComponent(label) +
      (action ? "/" + action : "");
    var headers = authHeaders();
    if (method === "POST") { headers["Content-Type"] = "application/json"; }
    var opts = { method: method, headers: headers };
    if (body) { opts.body = JSON.stringify(body); }
    return fetch(path, opts)
      .then(function (res) {
        return res.json().then(function (data) {
          return { status: res.status, data: data };
        });
      });
  }

  // Success toast per action, then pollTick (the session stays). Kill,
  // Delete and Rename navigate, so they are handled separately.
  var ACTION_SUCCESS_NOTICE = {
    stop: "ui.done.stop", resume: "ui.done.resume", clearqueue: "ui.done.clearqueue",
    compact: "ui.done.compact", perms: "ui.done.perms", restart: "ui.done.restart",
    bringback: "ui.done.bringback", clear: "ui.done.clear"
  };

  // A Claude Code background job still working on the conversation: ask
  // here, in the app, and ask again with `force` (never a chat card).
  function askBackgroundBusy(label, action, detail, mode) {
    openConfirm({
      title: plain(detail), body: "",
      confirmLabel: t("ui.btn.bg_force"), cancelLabel: t("ui.btn.bg_leave"),
      onConfirm: function () { runDetailAction(label, action, mode, true); }
    });
  }

  function runDetailAction(label, action, mode, force) {
    var method = ACTION_METHODS[action];
    var body = action === "perms" ? (force ? { mode: mode, force: true } : { mode: mode })
      : (force ? { force: true } : null);
    return postSessionAction(label, ACTION_PATHS[action], method, body).then(function (r) {
      if (action === "kill" || action === "delete") {
        if (r.status === 200 || (r.status === 404 && action === "kill")) {
          // Kill's race (socket already gone) reads as gone either way.
          showNotice(t(r.status === 404 ? "ui.done.already_gone"
            : (action === "kill" ? "ui.done.kill" : "ui.done.delete")), "ok");
          showGrid();
          return;
        }
        showNotice(plain((r.data && r.data.detail) || t("ui.action.failed")), "err");
        return;
      }
      // stop / resume / clearqueue / compact / perms / restart / bringback
      if (r.status === 409 && r.data && r.data.error === "bg_busy" && r.data.can_force &&
          !force) {
        askBackgroundBusy(label, action, r.data.detail || "", mode);
        return;
      }
      if (r.status === 200) {
        // A resume that came back in Auto (Full access needs an admin)
        // says so; an Ask/Auto switch is sent, not yet confirmed.
        var done = (action === "perms" && r.data && r.data.status === "sent")
          ? "ui.done.mode_sent" : (ACTION_SUCCESS_NOTICE[action] || "ui.done.generic");
        showNotice(((action === "resume" || action === "stop") && r.data && r.data.detail)
          ? plain(r.data.detail) : t(done), "ok");
        pollTick();
        return;
      }
      showNotice(plain((r.data && r.data.detail) || t("ui.action.failed")), "err");
    }).catch(function () {
      showNotice(t("ui.action.unreachable"), "err");
    });
  }

  function openActionMenu() {
    var data = lastDetailData;
    if (!data || !data.actions) { return; }
    var menu = document.getElementById("action-menu");
    menu.innerHTML = "";

    var rendered = 0;
    var controlRendered = 0;
    var dividerInserted = false;
    MENU_KEYS.forEach(function (key) {
      var spec = data.actions[key];
      if (!spec) { return; }
      rendered++;

      // One hairline before the first destructive item, only when a
      // control item precedes it.
      if (CONFIRM_ACTIONS[key] && !dividerInserted && controlRendered > 0) {
        var divider = document.createElement("div");
        divider.className = "menu-divider";
        menu.appendChild(divider);
        dividerInserted = true;
      }
      if (!CONFIRM_ACTIONS[key]) { controlRendered++; }

      var entries = [{
        title: t(ACTION_TITLES[key]), danger: !!CONFIRM_ACTIONS[key],
        available: spec.available, reason: spec.reason
      }];
      entries.forEach(function (entry) {
        var item = document.createElement("button");
        item.type = "button";
        item.className = "menu-item act-" + key + (entry.danger ? " is-danger" : "");
        item.setAttribute("role", "menuitem");
        // Icon node plus label node; textContent stays the action name.
        var glyph = document.createElement("span");
        glyph.className = "menu-icon";
        glyph.innerHTML = icon(key);
        var text = document.createElement("span");
        text.className = "menu-label";
        text.textContent = entry.title;
        item.appendChild(glyph);
        item.appendChild(text);
        if (!entry.available) {
          item.disabled = true;
        } else {
          item.addEventListener("click", function () {
            onMenuItemTap(data.label, key);
          });
        }
        menu.appendChild(item);

        // An action that cannot run says why, under itself.
        if (!entry.available && entry.reason) {
          var note = document.createElement("div");
          note.className = "menu-note";
          note.textContent = plain(entry.reason);
          menu.appendChild(note);
        }
      });
    });
    if (!rendered) { return; }

    overlayGuard = { fn: actionsSignature, sig: actionsSignature(data) };
    document.getElementById("overlay").hidden = false;
    menu.hidden = false;
    document.getElementById("confirm-modal").hidden = true;
    document.getElementById("detail-menu-btn").setAttribute("aria-expanded", "true");
    overlayCloser = closeOverlay;
    syncChrome();
  }

  function onMenuItemTap(label, action) {
    if (!CONFIRM_ACTIONS[action]) {
      closeOverlay();
      runDetailAction(label, action);
      return;
    }

    if (action === "clear") {
      // Summary first: what happens to the conversation, then the button.
      openConfirm({
        label: label,
        action: action,
        title: t("ui.confirm.clear", { session: label }),
        body: t("ui.confirm.clear_body"),
        confirmLabel: t(ACTION_TITLES.clear)
      });
      return;
    }
    if (action === "restart") {
      openConfirm({
        label: label,
        action: action,
        title: t("ui.confirm.restart", { session: label }),
        body: t("ui.confirm.restart_body"),
        confirmLabel: t(ACTION_TITLES.restart)
      });
      return;
    }

    openConfirm({
      label: label,
      action: action,
      title: t(action === "kill" ? "ui.confirm.kill" : "ui.confirm.delete", { session: label }),
      body: t(action === "kill" ? "ui.confirm.kill_body" : "ui.confirm.delete_body"),
      confirmLabel: t(ACTION_TITLES[action])
    });
  }

  // The one confirm dialog: destructive session actions, "Reset to
  // defaults", the running-sessions question and the session page's
  // sheets. The question's steps pass: okClass ("" draws Confirm in the
  // accent, the default is red), node (drawn under the body), noCancel,
  // noButtons (a step in flight), stacked (long button words one per
  // row), onCancel and stays (see above). A sheet passes sheet (rises from
  // the bottom), noOk (choices instead of a Confirm) and returnFocus (the
  // control that opened it gets the focus back).
  function openConfirm(opts) {
    resetConfirmLayout();
    overlayGuard = null;
    overlayReturn = opts.returnFocus || null;
    confirmAction = opts.label
      ? { label: opts.label, action: opts.action, mode: opts.mode || null } : null;
    confirmRun = opts.onConfirm || null;
    confirmCancel = opts.onCancel || null;
    confirmStays = !!opts.stays;
    var titleEl = document.getElementById("confirm-title");
    titleEl.textContent = opts.title || "";
    titleEl.hidden = !opts.title;
    var bodyEl = document.getElementById("confirm-body");
    bodyEl.textContent = opts.body || "";
    bodyEl.hidden = !opts.body;   // a question alone has no body
    if (opts.node) {
      var extra = document.getElementById("confirm-extra");
      extra.appendChild(opts.node);
      extra.hidden = false;
    }
    var ok = document.getElementById("confirm-ok");
    ok.textContent = opts.confirmLabel || "";
    ok.className = "modal-btn" + (opts.okClass === undefined ? " is-danger"
                                  : (opts.okClass ? " " + opts.okClass : ""));
    var cancel = document.getElementById("confirm-cancel");
    cancel.textContent = opts.cancelLabel || t("ui.btn.cancel");
    cancel.hidden = !!opts.noCancel;
    ok.hidden = !!opts.noOk;
    var acts = document.getElementById("confirm-actions");
    acts.hidden = !!opts.noButtons;
    acts.classList.toggle("is-stacked", !!opts.stacked);
    document.getElementById("overlay").classList.toggle("is-sheet", !!opts.sheet);
    document.getElementById("confirm-modal").classList.toggle("is-sheet", !!opts.sheet);
    document.getElementById("action-menu").hidden = true;
    document.getElementById("overlay").hidden = false;
    document.getElementById("confirm-modal").hidden = false;
    document.getElementById("detail-menu-btn").setAttribute("aria-expanded", "false");
    overlayCloser = dismissOverlay;
    syncChrome();
    // Focus lands on Cancel, not the destructive button.
    var first = (opts.noCancel && !opts.noOk) ? ok : cancel;
    if (!opts.noButtons && first.focus) {
      try { first.focus(); } catch (e) { /* older webview */ }
    }
  }

  // ---- Rename: in place, the name turns into a field --------------------
  // Client-side checks mirror launch.validate_session_name as a
  // courtesy; the server is the gate.
  var RENAME_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9_-]*$/;
  // Mirrors aipager.dtach.inject._RESERVED. Kept in sync by
  // tests/test_reserved_name_reconciliation.py, which fails if the two
  // drift - this list went stale once already, missing every command
  // added after it was written.
  var RENAME_RESERVED = {
    "app": true, "clear": true, "clearqueue": true, "delete": true, "diff": true,
    "effort": true,
    "help": true, "kill": true, "language": true, "list": true, "ls": true,
    "mode": true, "model": true, "new": true,
    "now": true, "perms": true, "rename": true, "reset": true, "restart": true,
    "resume": true,
    "settings": true, "start": true, "status": true, "stop": true,
    "update": true, "usage": true, "whoami": true
  };

  function renameValidationError(value) {
    var trimmed = (value || "").trim();
    if (!trimmed) { return t("ui.rename.empty"); }
    if (trimmed.length > 64) {
      return t("ui.rename.too_long", { max: 64 });
    }
    if (!RENAME_NAME_RE.test(trimmed)) {
      return t("ui.rename.pattern");
    }
    if (RENAME_RESERVED[trimmed.toLowerCase()]) {
      return t("ui.rename.reserved", { name: trimmed });
    }
    return "";
  }

  // {label, sending} while the name is being edited.
  var renameEdit = null;

  // The pencil beside the name: for a viewer who may change the session,
  // disabled with the server's reason when it cannot be renamed now.
  function renderRenameButton(data) {
    var btn = document.getElementById("detail-rename-btn");
    var spec = data.actions && data.actions.rename;
    btn.hidden = data.can_act === false || !spec || !!renameEdit;
    btn.disabled = !(spec && spec.available);
    setAttr(btn, "title", spec && !spec.available ? plain(spec.reason || "") : "");
  }

  function refreshRenameValidity() {
    var input = document.getElementById("detail-rename-input");
    var errEl = document.getElementById("detail-rename-error");
    var err = renameValidationError(input.value);
    document.getElementById("detail-rename-save").disabled =
      !!err || !!(renameEdit && renameEdit.sending);
    errEl.textContent = err;
    errEl.hidden = !err;
  }

  function openRenameInline() {
    var data = lastDetailData;
    var btn = document.getElementById("detail-rename-btn");
    if (!data || btn.hidden || btn.disabled) { return; }
    renameEdit = { label: data.label, sending: false };
    document.getElementById("detail-label").hidden = true;
    btn.hidden = true;
    document.getElementById("detail-rename").hidden = false;
    var input = document.getElementById("detail-rename-input");
    input.value = data.label;
    refreshRenameValidity();
    // Rename is "start typing".
    if (input.focus) {
      try { input.focus(); input.select(); } catch (e) { /* older webview */ }
    }
  }

  // Escape, Cancel, Back, another session or a language switch: the name
  // comes back as it was and nothing is sent. Returns whether one was open.
  function cancelRenameInline(noFocus) {
    if (!renameEdit) { return false; }
    renameEdit = null;
    document.getElementById("detail-rename").hidden = true;
    document.getElementById("detail-rename-error").hidden = true;
    document.getElementById("detail-label").hidden = false;
    var btn = document.getElementById("detail-rename-btn");
    if (lastDetailData) { renderRenameButton(lastDetailData); } else { btn.hidden = false; }
    if (!noFocus && btn.focus) { try { btn.focus(); } catch (e) { /* older webview */ } }
    return true;
  }

  function saveRenameInline() {
    if (!renameEdit || document.getElementById("detail-rename-save").disabled) { return; }
    var newLabel = document.getElementById("detail-rename-input").value.trim();
    renameEdit.sending = true;
    refreshRenameValidity();
    submitRename(renameEdit.label, newLabel);
  }

  function submitRename(oldLabel, newLabel) {
    fetch("/api/sessions/" + encodeURIComponent(oldLabel) + "/rename", {
      method: "POST",
      headers: authHeaders(true),
      body: JSON.stringify({ label: newLabel })
    }).then(function (res) {
      return res.json().then(function (data) {
        return { status: res.status, data: data };
      });
    }).then(function (r) {
      var edit = (renameEdit && renameEdit.label === oldLabel) ? renameEdit : null;
      if (edit) { edit.sending = false; }
      if (r.status === 200) {
        var body = r.data || {};
        showNotice(t(body.changed === false ? "ui.done.rename_same" : "ui.done.rename"), "ok");
        cancelRenameInline(true);
        // The old label would 404: go to the new one.
        openDetail(body.label || newLabel);
        return;
      }
      var why = plain((r.data && r.data.detail) || t("ui.rename.failed"));
      if (!edit) { showNotice(why, "err"); return; }
      // Refused: the field stays open with what was typed, and says why.
      refreshRenameValidity();
      var errEl = document.getElementById("detail-rename-error");
      errEl.textContent = why;
      errEl.hidden = false;
    }).catch(function () {
      if (renameEdit && renameEdit.label === oldLabel) {
        renameEdit.sending = false;
        refreshRenameValidity();
      }
      showNotice(t("ui.action.unreachable"), "err");
    });
  }

  function onConfirmTap() {
    var pending = confirmAction;
    var run = confirmRun;
    if (confirmStays) {
      if (run) { run(); }
      return;
    }
    closeOverlay();
    if (run) { run(); return; }
    if (pending) { runDetailAction(pending.label, pending.action, pending.mode); }
  }

  // The kebab shows only when there are actions.
  function renderDetailActions(data) {
    var kebab = document.getElementById("detail-menu-btn");
    var count = 0;
    if (data && data.actions) {
      MENU_KEYS.forEach(function (k) { if (data.actions[k]) { count++; } });
    }
    kebab.hidden = count === 0;

    // An offer change must not redraw an open menu or sheet.
    if (overlayCloser && overlayGuard && overlayGuard.fn(data) !== overlayGuard.sig) {
      closeOverlay();
      showNotice(t("ui.menu.changed"));
    }
  }

  // ---- view switching ---------------------------------------------------

  // Independent collapsible sections, collapsed by default, below the reply.
  var diffOpen = false;
  var timelineOpen = false;

  function toggleDiff() {
    diffOpen = !diffOpen;
    document.getElementById("panel-diff").hidden = !diffOpen;
    if (diffOpen) { loadDiffIfNeeded(); }
    updateDiffHeader();
  }

  function toggleTimeline() {
    timelineOpen = !timelineOpen;
    document.getElementById("panel-timeline").hidden = !timelineOpen;
    updateSectionHeaders(lastDetailData);
  }

  function openDetail(label) {
    diffOpen = false;
    timelineOpen = false;
    cancelRenameInline(true);
    lastDiffData = null;
    // Navigating to a (possibly different) session must never carry an
    // open menu or a half-answered confirm along with it.
    closeOverlay();
    // Reset the detail payload too: renderDiff names the repo from
    // lastDetailData.cwd, and expanding "Changed files" on this session
    // before its own detail poll lands would otherwise name the PREVIOUS
    // session's directory next to this one's diff.
    lastDetailData = null;
    // A focus held for the last session's controls is not this one's.
    heldFocus = null;
    modelFocusHeld = false;
    document.getElementById("panel-diff").hidden = true;
    document.getElementById("panel-timeline").hidden = true;
    diffLoadedForLabel = null;
    showView("detail", { label: label });

    // Paint from the grid's row so the page is never blank; the poll
    // overwrites it.
    var known = lastSessionsByLabel[label];
    detailSig = Object.create(null);
    if (known) {
      paintHeader(known);
    } else {
      paintHeader({ label: label, status: "unknown", context_pct: 0 });
      setText(document.getElementById("detail-status"), "");
      setText(document.getElementById("detail-state"), "");
    }
    document.getElementById("detail-quick").hidden = true;
    document.getElementById("detail-activity").hidden = true;
    document.getElementById("detail-waiting").hidden = true;
    // The previous session's settings and pencil must not linger.
    document.getElementById("detail-settings").hidden = true;
    document.getElementById("detail-rename-btn").hidden = true;
    document.getElementById("detail-info").hidden = false;
    var facts = document.getElementById("detail-facts");
    facts.innerHTML = "";
    for (var i = 0; i < 4; i++) {
      var cell = make("div", "fact");
      skeleton(cell, 2);
      facts.appendChild(cell);
    }
    skeleton(document.getElementById("detail-preview"), 2);
    skeleton(document.getElementById("session-settings-groups"), 4, "skel-row");

    loadSessionSettings(label);
    pollTick();
  }

  function showGrid() {
    // Leaving the detail page - the same rule as openDetail.
    cancelRenameInline(true);
    closeOverlay();
    // Back from a sub-page returns to whichever top-level tab was active.
    if (mainTab === "usage") { openUsage(); return; }
    if (mainTab === "artifacts") { openArtifactsTab(); restoreTabScroll("artifacts"); return; }
    var tab = mainTab === "settings" ? "settings" : "grid";
    showView(tab);
    restoreTabScroll(tab);
    pollTick();
  }



  // ---- settings group rendering (shared by all three surfaces) --------
  //
  // Collapsed by default: the heading and the value in force. All options
  // at once was what the operator called "lost in there".
  var openGroups = Object.create(null);

  // Schema text is shared with /settings in the chat, where titles lead
  // with an emoji and labels carry a separator ("Off - busy card only").
  // The page has its own line icons, so titles lose the leading emoji and
  // the collapsed header shows only the lead of a label ("Off"); the row
  // keeps the whole label.
  // Strips the leading emoji token (and a right-to-left mark before it),
  // never a word in any script.
  function groupTitle(s) { return plain(s).replace(/^[^\p{L}\p{N}\s]+\s+/u, ""); }
  function labelLead(s) {
    var t = String(s === null || s === undefined ? "" : s);
    var cut = t.indexOf(" - ");
    if (cut < 0) { cut = t.indexOf(" \u2014 "); }
    return plain(cut > 0 ? t.slice(0, cut) : t);
  }

  function renderOptionGroup(host, opts) {
    // opts: {key, title, options[], current, defaultValue, disabled, onPick,
    //        rerender, valueText, reveal}. valueText (new form only)
    // overrides the header for a typed value. reveal = {after, node}: a
    // persistent node moved under that row, so typing survives a render.
    // An option may carry create: true (dashed row) and active: <bool>
    // (selected state for an action row, which cannot use `current`).
    var isOpen = !!openGroups[opts.key];
    var wrap = document.createElement("div");
    wrap.className = "grp" + (isOpen ? " is-open" : "");

    var head = document.createElement("button");
    head.type = "button";
    head.className = "grp-head";
    head.setAttribute("aria-expanded", isOpen ? "true" : "false");

    var title = document.createElement("span");
    title.className = "grp-title";
    title.textContent = groupTitle(opts.title);

    var value = document.createElement("span");
    value.className = "grp-value";
    // Names (models, folders) and words share one list: each reads in its
    // own direction.
    if (opts.ltr) { value.setAttribute("dir", "auto"); }
    var currentOpt = null;
    opts.options.forEach(function (o) {
      if (o.value === opts.current) { currentOpt = o; }
    });
    value.textContent = opts.valueText !== undefined
      ? plain(opts.valueText)
      : (currentOpt ? labelLead(currentOpt.label) : "-");

    var caret = document.createElement("span");
    caret.className = "grp-caret";      // the chevron is drawn in CSS
    caret.setAttribute("aria-hidden", "true");

    head.appendChild(title);
    head.appendChild(value);
    head.appendChild(caret);
    head.addEventListener("click", function () {
      openGroups[opts.key] = !openGroups[opts.key];
      opts.rerender();
    });
    wrap.appendChild(head);

    if (isOpen) {
      var list = document.createElement("div");
      list.className = "grp-body";
      opts.options.forEach(function (o) {
        var row = document.createElement("button");
        row.type = "button";
        var isActive = o.active !== undefined
          ? !!o.active
          : o.value === opts.current;
        row.className = "choice" + (o.create ? " choice-new" : "") +
          (isActive ? " is-active" : "");
        if (opts.disabled) { row.disabled = true; }

        var main = document.createElement("span");
        // Button colours (Appearance): a dot in the colours the choice
        // paints, drawn by CSS (swatch-blue, swatch-green-red, ...).
        main.className = "choice-main" + (o.swatch && o.swatch.length
          ? " swatch swatch-" + o.swatch.join("-") : "");
        main.textContent = plain(o.label);
        if (opts.ltr) { main.setAttribute("dir", "auto"); }
        row.appendChild(main);

        // The tag marks the SCOPE's value, never the selection.
        if (opts.defaultValue !== undefined && o.value === opts.defaultValue) {
          var tag = document.createElement("span");
          tag.className = "tag";
          tag.textContent = t("ui.settings.default_tag");
          row.appendChild(tag);
        }
        if (o.help) {
          var help = document.createElement("span");
          help.className = "choice-help";
          help.textContent = plain(o.help);
          if (opts.ltr) { help.setAttribute("dir", "auto"); }
          row.appendChild(help);
        }
        if (!opts.disabled) {
          row.addEventListener("click", function () {
            haptic("select");
            opts.onPick(o.value);
          });
        }
        list.appendChild(row);
        // Right after the row that revealed it.
        if (opts.reveal && opts.reveal.after === o.value) {
          list.appendChild(opts.reveal.node);
        }
      });
      wrap.appendChild(list);
    }
    host.appendChild(wrap);
    // Handed back so the new form can update the header per keystroke.
    return { wrap: wrap, value: value };
  }


  // A shaped placeholder while a fetch is in flight: an empty panel
  // that fills in later read as "comes in with a delay".
  function skeleton(host, rows, cls) {
    host.innerHTML = "";
    for (var i = 0; i < rows; i++) {
      var d = document.createElement("div");
      d.className = "skel " + (cls || "skel-line") +
        (cls ? "" : [" w90", " w70", " w40"][i % 3]);
      host.appendChild(d);
    }
  }

  // ---- views ----------------------------------------------------------
  //
  // Every view is declared here once. Before this, visibility was a set of
  // per-function `hidden` assignments and pollTick branched on "grid or
  // else", so adding the new-session view in batch 5 silently made
  // pollTick treat it as a session detail: it fetched
  // /api/sessions/undefined, got a 404, and the 404 handler sent the
  // operator back to the grid ~2.5s after opening the form. A table means
  // a new view cannot be half-added - it either has an entry or it does
  // not render at all.
  //
  //   section  - the DOM section this view shows
  //   topLevel - true if the tab bar (Sessions|Artifacts|Usage|Settings) belongs on screen
  //              (it is top-level navigation; on a sub-page it competes
  //              with Telegram's BackButton and makes the page feel lost)
  //   polls    - "grid" | "detail" | null (no polling at all); the Artifacts
  //              tab polls as the grid does: the sessions read keeps the
  //              waiting badge live and notices an expired sign-in, and the
  //              list is read after it
  var VIEWS = {
    grid:     { section: "view-grid",     topLevel: true,  polls: "grid" },
    settings: { section: "view-settings", topLevel: true,  polls: null },
    detail:   { section: "view-detail",   topLevel: false, polls: "detail" },
    "new":    { section: "view-new",      topLevel: false, polls: null },
    report:   { section: "view-report",   topLevel: false, polls: null },
    usage:    { section: "view-usage",    topLevel: true,  polls: null },
    artifacts: { section: "view-artifacts", topLevel: true, polls: "grid" },
    artifact: { section: "view-artifact", topLevel: false, polls: null },
    share:    { section: "view-share",    topLevel: false, polls: null },
    access:   { section: "view-access",   topLevel: false, polls: null }
  };

  // ---- Telegram chrome: MainButton and vertical swipes ------------------
  // MainButton mirrors the in-page primary action ("Start session",
  // "Answer in chat") and hides elsewhere and under a menu or dialog.
  var mainAction = null;       // what a MainButton tap does right now
  var mainKey = "";            // the params last sent, to skip repeats
  var mainWired = false;
  var swipesOff = false;
  var submitting = false;      // the new-session POST is in flight

  function mainButton() {
    var mb = tg && tg.MainButton;
    return mb && typeof mb.setParams === "function" ? mb : null;
  }

  function syncMainButton() {
    var mb = mainButton();
    if (!mb) { return; }
    var root = document.documentElement;
    if (root && root.classList) { root.classList.add("has-mainbutton"); }
    if (!mainWired && typeof mb.onClick === "function") {
      mb.onClick(function () { if (mainAction) { mainAction(); } });
      mainWired = true;
    }
    var params = { is_visible: false };
    var action = null;
    var label = currentView.label;
    if (!overlayCloser && currentView.type === "new") {
      params = { text: t("ui.btn.start_session"), is_visible: true,
                 is_active: !document.getElementById("new-create").disabled };
      action = function () {
        if (!document.getElementById("new-create").disabled) { submitNewSession(); }
      };
    } else if (!overlayCloser && currentView.type === "detail" && lastDetailData &&
               lastDetailData.label === label && lastDetailData.answer &&
               lastDetailData.answer.available) {
      params = { text: t("ui.btn.answer_in_chat"), is_visible: true,
                 is_active: !answering[label] };
      action = function () { answerPrompt(label); };
    } else if (!overlayCloser && currentView.type === "report") {
      params = rp.result
        ? { text: t(rp.result.retry ? "ui.btn.try_again" : "ui.btn.done"), is_visible: true,
            is_active: true }
        : { text: t("ui.btn.send_report"), is_visible: true, is_active: rpCanSend() };
      action = rp.result ? rpDone : rpSend;
    }
    mainAction = action;
    var busy = submitting || (currentView.type === "detail" && !!answering[label]) ||
      (currentView.type === "report" && rp.sending);
    var key = JSON.stringify([params, busy && params.is_visible]);
    if (key === mainKey) { return; }
    mainKey = key;
    try {
      mb.setParams(params);
      if (busy && params.is_visible && typeof mb.showProgress === "function") {
        mb.showProgress(false);
      } else if (typeof mb.hideProgress === "function") {
        mb.hideProgress();
      }
    } catch (e) { /* older client */ }
  }

  // No swipe-to-dismiss while typing (a new session, a report) or in a dialog.
  function syncSwipes() {
    var off = currentView.type === "new" || currentView.type === "report" || !!overlayCloser;
    // An artifact's page scrolls inside its frame: a swipe there must not
    // close the app.
    off = off || currentView.type === "artifact";
    if (off === swipesOff || !tg || !tgAtLeast("7.7")) { return; }
    var fn = off ? tg.disableVerticalSwipes : tg.enableVerticalSwipes;
    if (typeof fn !== "function") { return; }
    swipesOff = off;
    try { fn.call(tg); } catch (e) { /* older client */ }
  }

  function syncChrome() {
    syncMainButton();
    syncSwipes();
  }

  // Where each top-level tab was scrolled when one of its pages opened,
  // so Back returns there (operator, 2026-12-13). Kept only for Back: a
  // tab switch or a chat switch forgets it.
  var tabScroll = Object.create(null);

  function keepTabScroll(toName) {
    var from = VIEWS[currentView.type];
    var to = VIEWS[toName];
    if (from && from.topLevel && to && !to.topLevel) {
      tabScroll[currentView.type] = window.pageYOffset || 0;
    }
  }

  // After the tab's page is drawn (a frame later), back to where it was,
  // or as near as the page is long now.
  function restoreTabScroll(name) {
    var y = tabScroll[name];
    delete tabScroll[name];
    if (typeof y !== "number" || y <= 0) { return; }
    var go = function () {
      if (currentView.type !== name) { return; }
      var root = document.documentElement;
      var max = Math.max(0, root.scrollHeight - window.innerHeight);
      window.scrollTo(0, Math.min(y, max));
      // The cards at the new place, in this frame (no blank one).
      if (name === "artifacts") { artDraw(); }
    };
    if (typeof window.requestAnimationFrame === "function") { window.requestAnimationFrame(go); }
    else { go(); }
  }

  function showView(name, extra) {
    var spec = VIEWS[name];
    if (!spec) { return; }            // unknown view: change nothing
    keepTabScroll(name);
    // Leaving an artifact's page unloads it (a heavy page shares the
    // app's memory on phones).
    if (currentView.type === "artifact" && name !== "artifact") { artClearFrame(); }
    currentView = { type: name };
    if (extra) {
      for (var k in extra) {
        if (Object.prototype.hasOwnProperty.call(extra, k)) {
          currentView[k] = extra[k];
        }
      }
    }
    for (var key in VIEWS) {
      if (Object.prototype.hasOwnProperty.call(VIEWS, key)) {
        document.getElementById(VIEWS[key].section).hidden = key !== name;
      }
    }
    document.getElementById("tabbar").hidden = !spec.topLevel;
    // An artifact's page takes the whole window (the app's header goes).
    var root = document.documentElement;
    if (root && root.classList) { root.classList.toggle("is-art", name === "artifact"); }
    // The chat switcher is top-level navigation too.
    document.getElementById("chat-switch").hidden = !spec.topLevel || !chatSwitcherShown();
    if (tg && tg.BackButton) {
      if (spec.topLevel) { tg.BackButton.hide(); } else { tg.BackButton.show(); }
    }
    syncChrome();
  }

  // ---- settings -------------------------------------------------------

  var settingsData = null;   // {schema, values, can_edit} from the server

  // The viewer's own App language: above the chat's preferences, never
  // disabled (it is personal, not an admin's), every word from the server.
  function renderAppLanguage() {
    var host = document.getElementById("settings-app-language");
    var hint = document.getElementById("settings-app-language-hint");
    if (!host) { return; }
    host.innerHTML = "";
    var al = settingsData && settingsData.app_language;
    if (!al) {
      if (hint) { hint.hidden = true; hint.textContent = ""; }
      return;
    }
    renderOptionGroup(host, {
      key: "app:language",
      title: al.title,
      options: al.options || [],
      current: al.value,
      disabled: false,
      rerender: renderSettings,
      onPick: function (value) { saveAppLanguage(value); }
    });
    if (hint) {
      hint.textContent = al.hint || "";
      hint.hidden = !al.hint;
    }
  }

  function renderSettings() {
    var root = document.getElementById("settings-groups");
    root.innerHTML = "";
    renderAppearance();
    if (!settingsData) { return; }
    renderAppLanguage();
    document.getElementById("settings-readonly").hidden = !!settingsData.can_edit;

    settingsData.schema.forEach(function (group) {
      renderOptionGroup(root, {
        key: "scope:" + group.field,
        title: group.title,
        options: group.options,
        current: settingsData.values[group.field],
        disabled: !settingsData.can_edit,
        rerender: renderSettings,
        onPick: function (value) {
          savePreference(group.field, value);
        }
      });
    });
  }

  // Button colours (/settings → 🎨 Appearance): chat-wide, saved through
  // /api/appearance/<field>, the same edit rule as the chat's preferences.
  // A section of its own after them, hidden until the chat's settings
  // arrive (another chat's colours never stay on screen).
  function renderAppearance() {
    var box = document.getElementById("settings-appearance");
    var root = document.getElementById("settings-appearance-groups");
    root.innerHTML = "";
    var ap = settingsData && settingsData.appearance;
    box.hidden = !ap || !ap.schema || !ap.schema.length;
    if (box.hidden) { return; }
    document.getElementById("settings-appearance-readonly").hidden = !!settingsData.can_edit;
    ap.schema.forEach(function (group) {
      renderOptionGroup(root, {
        key: "appearance:" + group.field,
        title: group.title,
        options: group.options,
        current: ap.values[group.field],
        disabled: !settingsData.can_edit,
        rerender: renderSettings,
        onPick: function (value) { saveAppearance(group.field, value); }
      });
    });
  }

  // ---- Settings: the chat's model and effort for new sessions ----------
  // Saved through PUT /api/new-session-defaults/<field>, never switching a
  // running session. With sessions running, a dialog over the page then
  // asks: new sessions only, or also the running ones. For the model,
  // "also" turns it into a warning first (each conversation is re-read
  // without the prompt cache); its confirm posts the apply with
  // confirm_reread. The same dialog shows the switch in flight and the
  // report. Cancel, Back and the backdrop on the question mean new
  // sessions only; nothing closes it while the switch is in flight.
  var nsData = null;
  // {field, value, count, stage: "offer"|"warn"|"applying"|"report", results}
  var nsOffer = null;

  function loadNewSessionDefaults() {
    var epoch = chatEpoch;
    apiFetch("/api/new-session-defaults").then(function (data) {
      if (epoch !== chatEpoch) { return; }
      nsData = data;
      renderNewSessions();
    }).catch(function () { /* the section stays hidden */ });
  }

  function nsShown(field, value) {
    if (field === "effort") { return effortShown(value); }
    return value || t("ui.ns.default_model");
  }

  function renderNewSessions() {
    var box = document.getElementById("settings-ns");
    var root = document.getElementById("settings-ns-groups");
    root.innerHTML = "";
    box.hidden = !nsData;
    if (!nsData) { return; }
    document.getElementById("settings-ns-readonly").hidden = !!nsData.can_change;
    var options = [{ value: "", label: t("ui.ns.default_model") }].concat(
      (nsData.models || []).map(function (m) {
        return { value: m.label, label: m.label, help: plain(m.hint || "") };
      }));
    renderOptionGroup(root, {
      key: "ns:model",
      title: t("ui.model.title"),
      options: options,
      current: nsData.model || "",
      ltr: true,
      disabled: !nsData.can_change,
      rerender: renderNewSessions,
      onPick: function (value) { saveNewSessionDefault("model", value); }
    });
    renderOptionGroup(root, {
      key: "ns:effort",
      title: t("ui.effort.title"),
      options: effortOptions(),
      current: nsData.effort || "auto",
      ltr: true,
      disabled: !nsData.can_change,
      rerender: renderNewSessions,
      onPick: function (level) { saveNewSessionDefault("effort", level === "auto" ? "" : level); }
    });
  }

  // Draws nsOffer's step into the confirm dialog.
  function renderNsModal() {
    var o = nsOffer;
    if (!o) { return; }
    var shown = nsShown(o.field, o.value);
    if (o.stage === "offer") {
      openConfirm({
        title: tn(o.field === "model" ? "ui.ns.offer_model" : "ui.ns.offer_effort",
                  o.count, { value: shown }),
        cancelLabel: t("ui.ns.only"),
        confirmLabel: t("ui.ns.also"),
        okClass: "",
        stacked: true,
        stays: true,
        onConfirm: function () {
          if (nsOffer !== o) { return; }
          if (o.field === "model") {
            o.stage = "warn";
            renderNsModal();
          } else {
            applyNewSessionDefault(false);
          }
        }
      });
      return;
    }
    if (o.stage === "warn") {
      openConfirm({
        node: warningCallout(["ui.warn.body", "ui.warn.cheaper"]),
        confirmLabel: tn("ui.warn.go", o.count),
        stacked: true,
        stays: true,
        onConfirm: function () {
          if (nsOffer === o) { applyNewSessionDefault(true); }
        }
      });
      return;
    }
    if (o.stage === "applying") {
      // The switch is in flight: Back, Escape and the backdrop wait for
      // it. Only when it takes unusually long does a Close come back (the
      // sessions still switch; the chat shows what happened to each).
      openConfirm({
        title: t("ui.ns.applying"),
        noButtons: !o.slow,
        confirmLabel: t("ui.btn.close"),
        okClass: "",
        noCancel: true,
        onCancel: o.slow ? null : function () { /* stays open until the report */ }
      });
      return;
    }
    var list = document.createElement("ul");
    list.className = "ns-lines";
    var anySwitched = false;
    (o.results || []).forEach(function (r) {
      var li = document.createElement("li");
      var name = document.createElement("span");
      name.setAttribute("dir", "ltr");
      name.className = "ns-name";
      name.textContent = r.label;
      var what = document.createElement("span");
      what.setAttribute("dir", "auto");
      var text;
      if (r.result === "switched" || r.result === "downgraded") {
        anySwitched = true;
        text = "✅ " + t("ui.ns.result_switched",
                         { now: o.field === "effort" ? effortShown(r.now) : (r.now || shown) });
      } else if (r.result === "already") {
        text = "✅ " + t("ui.ns.result_already");
      } else if (r.result === "kept") {
        text = "❔ " + t("ui.ns.result_kept", { now: effortShown(r.now) });
      } else if (r.result === "skipped" || r.result === "cancelled_dialog") {
        text = "⏭ " + plain(r.detail || "");
      } else {
        text = "❔ " + t("ui.ns.result_unconfirmed");
      }
      what.textContent = text;
      li.appendChild(name);
      li.appendChild(what);
      list.appendChild(li);
    });
    var report = document.createElement("div");
    report.className = "ns-report";
    report.appendChild(list);
    if (o.field === "effort" && anySwitched) {
      var next = document.createElement("p");
      next.className = "note";
      next.textContent = t("ui.ns.effort_next");
      report.appendChild(next);
    }
    (o.savedNotes || []).forEach(function (line) {
      var saved = document.createElement("p");
      saved.className = "note";
      saved.setAttribute("dir", "auto");
      saved.textContent = plain(line);
      report.appendChild(saved);
    });
    openConfirm({
      title: t("ui.ns.report_title"),
      node: report,
      confirmLabel: t("ui.btn.close"),
      okClass: "",
      noCancel: true
    });
  }

  // How long the switch may take before the dialog offers Close anyway.
  var NS_APPLY_SLOW_MS = 60000;

  var nsSeq = 0;
  function saveNewSessionDefault(field, value) {
    if (!nsData || (nsData[field] || "") === value) { return; }
    var previous = nsData[field];
    var seq = ++nsSeq;
    nsData[field] = value;
    renderNewSessions();
    var epoch = chatEpoch;
    fetch("/api/new-session-defaults/" + encodeURIComponent(field), {
      method: "PUT",
      headers: authHeaders(true),
      body: JSON.stringify({ value: value })
    }).then(function (res) {
      if (res.status === 401 || res.status === 403) {
        var authErr = new Error("auth");
        authErr.authFailed = true;
        throw authErr;
      }
      if (!res.ok) { throw new Error("HTTP " + res.status); }
      return res.json();
    }).then(function (data) {
      if (epoch !== chatEpoch || seq !== nsSeq) { return; }
      nsData.model = data.values.model;
      nsData.effort = data.values.effort;
      nsData.running = data.running;
      renderNewSessions();
      // The question opens over Settings only, and never over another
      // dialog (a later save's answer, a confirm opened meanwhile).
      if (data.offer_running && !overlayCloser && currentView.type === "settings") {
        nsOffer = { field: field, value: data.values[field], count: data.running,
                    labels: data.running_labels || [], stage: "offer" };
        renderNsModal();
      } else {
        showNotice(t("ui.settings.saved"), "ok");
      }
    }).catch(function (err) {
      if (err && err.authFailed) { handleFetchError(err); return; }
      if (epoch !== chatEpoch || seq !== nsSeq) { return; }
      nsData[field] = previous;
      renderNewSessions();
      showNotice(t("ui.settings.save_failed"), "err");
    });
  }

  function applyNewSessionDefault(confirmed) {
    if (!nsOffer) { return; }
    var o = nsOffer;
    o.stage = "applying";
    renderNsModal();
    setTimeout(function () {
      if (nsOffer === o && o.stage === "applying") {
        o.slow = true;
        renderNsModal();
      }
    }, NS_APPLY_SLOW_MS);
    var epoch = chatEpoch;
    fetch("/api/new-session-defaults/apply", {
      method: "POST",
      headers: authHeaders(true),
      body: JSON.stringify({ field: o.field, value: o.value, confirm_reread: !!confirmed,
                             sessions: o.labels || [] })
    }).then(function (res) {
      return res.json().then(function (d) { return { status: res.status, data: d }; });
    }).then(function (r) {
      if (epoch !== chatEpoch || nsOffer !== o) { return; }
      if (r.status === 200) {
        o.stage = "report";
        o.results = (r.data && r.data.results) || [];
        o.savedNotes = (r.data && r.data.saved_notes) || [];
        renderNsModal();
      } else {
        closeOverlay();
        showNotice(t("ui.ns.apply_failed"), "err");
      }
    }).catch(function () {
      if (nsOffer !== o) { return; }
      closeOverlay();
      showNotice(t("ui.ns.apply_failed"), "err");
    });
  }

  var appearanceSeq = Object.create(null);
  function saveAppearance(field, value) {
    var ap = settingsData && settingsData.appearance;
    if (!ap || ap.values[field] === value) { return; }
    // Optimistic, with the previous value kept for a failed write.
    var previous = ap.values[field];
    var seq = (appearanceSeq[field] || 0) + 1;
    appearanceSeq[field] = seq;
    ap.values[field] = value;
    renderSettings();
    var epoch = chatEpoch;
    fetch("/api/appearance/" + encodeURIComponent(field), {
      method: "PUT",
      headers: authHeaders(true),
      body: JSON.stringify({ value: value })
    }).then(function (res) {
      if (res.status === 401 || res.status === 403) {
        var authErr = new Error("auth");
        authErr.authFailed = true;
        throw authErr;
      }
      if (!res.ok) { throw new Error("HTTP " + res.status); }
      return res.json();
    }).then(function (data) {
      if (epoch !== chatEpoch) { return; }        // saved in the chat left behind
      if (appearanceSeq[field] !== seq) { return; } // superseded - ignore
      var now = settingsData && settingsData.appearance;
      if (now) { now.values = data.values; }
      renderSettings();
      showNotice(t("ui.settings.saved"), "ok");
    }).catch(function (err) {
      if (err && err.authFailed) { handleFetchError(err); return; }
      if (epoch !== chatEpoch) { return; }
      if (appearanceSeq[field] !== seq) { return; }
      var now = settingsData && settingsData.appearance;
      if (now) { now.values[field] = previous; }
      renderSettings();
      showNotice(t("ui.settings.save_failed"), "err");
    });
  }

  var saveSeq = Object.create(null);
  function savePreference(field, value) {
    if (!settingsData || settingsData.values[field] === value) { return; }
    // Optimistic, with the previous value kept for a failed write.
    var previous = settingsData.values[field];
    var seq = (saveSeq[field] || 0) + 1;
    saveSeq[field] = seq;
    settingsData.values[field] = value;
    renderSettings();
    var epoch = chatEpoch;

    fetch("/api/preferences/" + encodeURIComponent(field), {
      method: "PUT",
      headers: authHeaders(true),
      body: JSON.stringify({ value: value })
    }).then(function (res) {
      if (res.status === 401 || res.status === 403) {
        var authErr = new Error("auth");
        authErr.authFailed = true;
        throw authErr;
      }
      if (!res.ok) { throw new Error("HTTP " + res.status); }
      return res.json();
    }).then(function (data) {
      if (epoch !== chatEpoch) { return; }     // saved in the chat left behind
      if (saveSeq[field] !== seq) { return; }   // superseded - ignore
      settingsData.values = data.values;
      renderSettings();
      showNotice(t("ui.settings.saved"), "ok");
      if (tg && tg.HapticFeedback) {
        try { tg.HapticFeedback.notificationOccurred("success"); } catch (e) { /* old client */ }
      }
    }).catch(function (err) {
      if (err && err.authFailed) {
        // The same terminal state every other request uses.
        handleFetchError(err);
        return;
      }
      if (epoch !== chatEpoch) { return; }     // failed in the chat left behind
      if (saveSeq[field] !== seq) { return; }   // superseded - ignore
      settingsData.values[field] = previous;
      renderSettings();
      showNotice(t("ui.settings.save_failed"), "err");
    });
  }

  var appLanguageSeq = 0;
  function saveAppLanguage(value) {
    var al = settingsData && settingsData.app_language;
    if (!al || al.value === value) { return; }
    // Optimistic, with the previous choice kept for a failed write.
    var previous = al.value;
    var seq = ++appLanguageSeq;
    al.value = value;
    renderSettings();
    fetch("/api/app-language", {
      method: "PUT",
      headers: authHeaders(true),
      body: JSON.stringify({ value: value })
    }).then(function (res) {
      if (res.status === 401 || res.status === 403) {
        var authErr = new Error("auth");
        authErr.authFailed = true;
        throw authErr;
      }
      if (!res.ok) { throw new Error("HTTP " + res.status); }
      return res.json();
    }).then(function (data) {
      if (seq !== appLanguageSeq) { return; }   // superseded - ignore
      var now = settingsData && settingsData.app_language;
      if (now) {
        now.value = data.value;
        now.effective = data.effective;
      }
      renderSettings();
      showNotice(data.confirmation, "ok");
      // The page changes language at once, no reload: Settings comes back
      // from the server in the new language.
      setUi(data.ui);
    }).catch(function (err) {
      if (err && err.authFailed) {
        handleFetchError(err);
        return;
      }
      if (seq !== appLanguageSeq) { return; }   // superseded - ignore
      var now = settingsData && settingsData.app_language;
      if (now) { now.value = previous; }
      renderSettings();
      showNotice(t("ui.settings.save_failed"), "err");
    });
  }

  function loadSettings() {
    // Re-entry shows held values; only a first visit gets the skeleton.
    if (settingsData) { renderSettings(); } else {
      renderAppearance();
      skeleton(document.getElementById("settings-groups"), 4, "skel-row");
    }
    var epoch = chatEpoch;
    apiFetch("/api/preferences")
      .then(function (data) {
        if (epoch !== chatEpoch) { return; }     // for the chat left behind
        settingsData = data;
        renderSettings();
        loadNewSessionDefaults();
        loadUpdates();
        renderReport();
        // A language chosen in the chat (/language) reaches an open page here.
        if ((data && data.ui) || L.code !== "en") { setUi(data && data.ui); }
      })
      .catch(handleFetchError);
  }

  // ---- problem reports (owner only, private chat) ---------------------
  // The page posts only the draft id and the note; the server sends its
  // kept draft and hands back a note not in its final form. Report values
  // reach the DOM only through textContent or escapeHtml.

  // RP_LATER only when aipager never answered (timeout, network error).
  // RP_TRY is wording.TRY_LATER (ui_text.REPORT_TRY_LATER; a test keeps the
  // two equal). Keys: the page shows them in its language.
  var RP_LATER = "ui.report.later";
  var RP_TRY = "ui.report.try_later";
  var RP_PANELS = {
    noowner: ["ui.report.panel.noowner_title", "ui.report.panel.noowner"],
    owner: ["ui.report.panel.owner_title", "ui.report.panel.owner"],
    group: ["ui.report.panel.group_title", "ui.report.panel.group"],
    build: ["ui.report.panel.build_title", "ui.report.panel.build"]
  };
  // The panels' one parameter: a terminal command, shown as code.
  var RP_PANEL_PARAMS = { noowner: { command: "`aipager report`" } };
  var RP_TITLES = { sent: "ui.report.sent_title", too_old: "ui.report.too_old_title",
                    daily_cap: "ui.report.daily_cap_title" };
  var RP_FEATURES = { miniapp: "ui.report.feature.miniapp",
    tunnel_managed: "ui.report.feature.tunnel_managed",
    tunnel_override: "ui.report.feature.tunnel_override",
    voice: "ui.report.feature.voice",
    diff_preview_any: "ui.report.feature.diff_preview_any",
    rich_summaries: "ui.report.feature.rich_summaries" };
  var RP_UPTIME = { "<10m": "ui.report.uptime.under_10m", "10m-1h": "ui.report.uptime.10m_1h",
    "1-24h": "ui.report.uptime.1h_24h", "1-7d": "ui.report.uptime.1d_7d",
    ">7d": "ui.report.uptime.over_week" };
  var RP_MODES = { personal: "ui.report.setup.personal", team: "ui.report.setup.team",
                   scope: "ui.report.setup.scope" };
  var RP_EXITS = { clean: "ui.report.exit.clean", crash: "ui.report.exit.crash",
                   reboot: "ui.report.exit.reboot" };
  var RP_NAMES = { macos: "macOS", darwin: "macOS", nixos: "NixOS", freebsd: "FreeBSD" };

  var rp = { max: 500, note: "", noteEpoch: -1, seq: 0, open: {} };

  function rpEl(id) { return document.getElementById(id); }

  function hideReport() {
    rpEl("report-block").hidden = true;
    rp.seq += 1;
    rp.draft = rp.report = rp.result = null;
    rp.note = "";
    rp.loading = rp.sending = false;
  }

  function renderReport() {
    if (!settingsData || !settingsData.can_report) { hideReport(); return; }
    rpEl("report-block").hidden = false;
  }

  // NOT apiFetch (a 403 must not end the app). No answer in 30 s rejects.
  function rpPost(path, body) {
    return new Promise(function (resolve, reject) {
      var done = false;
      function end(fn, v) { if (!done) { done = true; fn(v); } }
      setTimeout(function () { end(reject, new Error("timeout")); }, 30000);
      fetch(path, { method: "POST", headers: authHeaders(true), body: JSON.stringify(body) })
        .then(function (res) {
          return res.json().then(null, function () { return {}; }).then(function (data) {
            return { status: res.status, data: data || {} };
          });
        })
        .then(function (r) { end(resolve, r); }, function (e) { end(reject, e); });
    });
  }

  function rpNote() { return rpEl("rp-note").value.trim(); }
  // Code points, as the server counts them (an emoji is one, not two).
  function rpCount(s) { return s.replace(/[\uD800-\uDBFF][\uDC00-\uDFFF]/g, "x").length; }
  function rpCanSend() {
    return !!rp.draft && !rp.sending && !rp.result && rpCount(rpNote()) <= rp.max;
  }

  function rpSync() {
    var btn = rpEl("rp-send");
    btn.disabled = !rpCanSend();
    setText(btn, t(rp.sending ? "ui.btn.sending" : "ui.btn.send_report"));
    rpEl("rp-note").readOnly = !!rp.sending;
    syncMainButton();
  }

  // The line sits under the note; Send is often tapped from the bottom of
  // the page, so a message is brought into view and buzzes.
  function rpStatus(text, err) {
    var el = rpEl("rp-status");
    el.textContent = text || "";
    el.className = "rp-status" + (err ? " is-err" : "");
    el.hidden = !text;
    if (!text) { return; }
    haptic("notify", err ? "error" : "warning");
    if (el.scrollIntoView) {
      try { el.scrollIntoView({ behavior: "smooth", block: "center" }); } catch (e) { /* old webview */ }
    }
  }

  function rpFact(dl, label, value, wide) {
    var cell = make("div", "fact" + (wide ? " fact-wide" : ""));
    cell.appendChild(make("dt")).textContent = label;
    cell.appendChild(make("dd")).textContent = value;
    dl.appendChild(cell);
  }

  function rpName(s) {
    s = String(s || "");
    return RP_NAMES[s] || s.charAt(0).toUpperCase() + s.slice(1);
  }
  function rpTimes(n) { return n > 1 ? tn("ui.report.times", n) : t("ui.report.once"); }
  function rpObj(v) { return v && typeof v === "object" ? v : {}; }
  function rpJoin(o, fn) { return joinList(Object.keys(o).map(function (k) { return fn(k, o[k]); })); }

  function rpFacts() {
    var r = rp.report, a = rpObj(r.aipager), os = rpObj(r.os), c = rpObj(r.config);
    var rt = rpObj(r.runtime), fl = rpObj(r.flood), dl = rpEl("rp-facts"), more = rpEl("rp-more-facts");
    var sys = os.distro && os.distro !== "other"
      ? rpName(os.distro) + (os.distro_version ? " " + os.distro_version : "") : rpName(os.system);
    var mode = RP_MODES[c.mode] ? t(RP_MODES[c.mode]) : "";
    var digest = r.log_digest_24h || [], times = 0;
    digest.forEach(function (d) { times += d.n || 0; });
    dl.innerHTML = more.innerHTML = "";
    rpFact(dl, "aipager", a.version + " (" + a.install + ")");
    rpFact(dl, "Claude Code", rpObj(r.claude_code).version || t("ui.report.not_found"));
    rpFact(dl, t("ui.report.label.system"), os.container && os.container !== "none"
      ? t("ui.report.system_in", { system: sys, container: os.container }) : sys);
    rpFact(dl, "Python", rpObj(r.python).version);
    var setup = {
      mode: mode, dms: tn("ui.report.n_private_chats", c.scopes_dm || 0),
      groups: tn("ui.report.n_groups", c.scopes_group || 0),
      uptime: t(RP_UPTIME[rt.uptime] || "ui.report.uptime.unknown")
    };
    rpFact(dl, t("ui.report.label.setup"), t(mode
      ? (c.scopes_group ? "ui.report.setup_line" : "ui.report.setup_line_no_groups")
      : (c.scopes_group ? "ui.report.setup_line_no_mode" : "ui.report.setup_line_bare"),
      setup), 1);
    rpFact(more, t("ui.report.label.features"), joinList((c.features || []).map(function (f) {
      return RP_FEATURES[f] ? t(RP_FEATURES[f]) : f;
    })) || t("ui.report.none"), 1);
    rpFact(more, t("ui.report.label.libraries"), rpJoin(rpObj(r.deps), function (k, v) {
      return k + " " + (v === null ? t("ui.report.missing") : v);
    }) || t("ui.report.none"), 1);
    rpFact(more, t("ui.report.label.stops"), t("ui.report.stops", {
      last: t(RP_EXITS[rt.last_exit] || "ui.report.exit.unknown"),
      n: rt.unclean_exits_7d || 0 }), 1);
    rpFact(more, t("ui.report.label.limits"),
      tn("ui.report.limits", fl.bans_7d || 0, { load: num(fl.hour_load) }), 1);
    rpFact(more, t("ui.report.label.counts"), rpJoin(rpObj(r.counters_24h), function (k, v) {
      return k.replace(/_/g, " ") + " " + num(v);
    }) || t("ui.report.none"), 1);
    rpFact(more, t("ui.report.label.log"), digest.length
      ? tn("ui.report.log_line", digest.length, { times: rpTimes(times) })
      : t("ui.report.nothing_logged"), 1);
  }

  function rpErrTitle(e, area) {
    var type = String(e.type);
    return e.trigger === "crash" ? t("ui.report.err.crash")
      : e.trigger === "hook_cap" ? t("ui.report.err.hook_cap")
      : e.type === null || e.type === undefined ? t("ui.report.err.logged_in", { area: area })
      : t("ui.report.err.type_in", { area: area, type: type.charAt(0) === "<"
        ? t("ui.report.err.error") : type.slice(type.lastIndexOf(".") + 1) });
  }

  function rpRow(host, title, open, sub, onTap) {
    var btn = host.appendChild(make("button", "sect-toggle"));
    setDisclosure(btn, title, open, sub);
    btn.addEventListener("click", onTap);
  }

  function rpErrors() {
    var errs = rp.report.errors || [], host = rpEl("rp-errors");
    host.innerHTML = "";
    setText(rpEl("rp-err-title"), errs.length ? tn("ui.report.errors_n", errs.length)
      : t("ui.report.errors"));
    host.hidden = !errs.length;
    rpEl("rp-noerr").hidden = !!errs.length;
    errs.forEach(function (e, i) {
      if (i > 2 && !rp.all) { return; }
      var open = !!rp.open[i];
      rpRow(host, rpErrTitle(e, rp.areas[i] || "aipager"), open,
            t("ui.report.err_sub", { times: rpTimes(e.count), day: e.last_day }),
            function () { rp.open[i] = !open; rpErrors(); });
      if (!open) { return; }
      var panel = host.appendChild(make("div", "panel"));
      panel.appendChild(make("p", "sect-note")).textContent = t("ui.report.err_detail", {
        fingerprint: e.fingerprint, day: e.first_day,
        versions: joinList(e.versions_seen || []) });
      var body = panel.appendChild(make("div", "diff-body"));
      body.setAttribute("dir", "ltr");     // file:line function, code
      (e.frames || []).forEach(function (f) {
        body.appendChild(make("div", "diff-line")).textContent = f.file + ":" + f.line + "  " + f.fn;
      });
      if ((e.external || []).length) {
        panel.appendChild(make("p", "sect-note")).textContent =
          t("ui.report.also_through", { names: joinList(e.external) });
      }
    });
    if (errs.length > 3 && !rp.all) {
      rpRow(host, tn("ui.report.show_more", errs.length - 3), false, "",
            function () { rp.all = true; rpErrors(); });
    }
  }

  function rpToggles() {
    setDisclosure(rpEl("rp-more-btn"), t("ui.report.more"), !!rp.more);
    rpEl("rp-more-facts").hidden = !rp.more;
    setDisclosure(rpEl("rp-exact-btn"), t("ui.report.exact"), !!rp.exact);
    rpEl("rp-exact-wrap").hidden = !rp.exact;
    rpExact();
  }

  // The exact text sent: the draft in its own key order, the note last.
  function rpExact() {
    if (!rp.exact || !rp.report) { return; }
    var copy = {}, note = rpNote();
    for (var k in rp.report) {
      if (Object.prototype.hasOwnProperty.call(rp.report, k)) { copy[k] = rp.report[k]; }
    }
    if (note) { copy.note = note; }
    rpEl("rp-exact").textContent = JSON.stringify(copy, null, 2);
  }

  function rpOnInput() {
    var ta = rpEl("rp-note"), count = rpEl("rp-count"), hint = rpEl("rp-hint");
    rp.note = ta.value;
    rp.noteEpoch = chatEpoch;
    if (ta.scrollHeight) {
      ta.style.height = "auto";
      ta.style.height = ta.scrollHeight + 2 + "px";
    }
    var n = rpCount(rpNote()), over = n - rp.max;
    setText(count, num(n) + " / " + num(rp.max));
    setClass(count, "rp-count" + (over > 0 ? " is-over" : over > -51 ? " is-near" : ""));
    setText(hint, over > 0 ? tn("ui.report.too_long", over) : t("ui.report.as_written"));
    setClass(hint, over > 0 ? "is-over" : "");
    rpExact();
    rpSync();
  }

  // The result panel. A `code` part of the line becomes a <code>.
  function rpResult(title, line, ok, ref, retry) {
    var el = rpEl("rp-result-line");
    rp.result = { retry: retry };
    rpEl("rp-form").hidden = rpEl("rp-hero").hidden = true;
    rpEl("rp-result").hidden = false;
    rpEl("rp-badge").className = "rp-badge" + (ok ? " is-ok" : "");
    rpEl("rp-badge").innerHTML = icon(ok ? "check" : "question");
    rpEl("rp-result-title").textContent = title;
    el.textContent = "";
    String(line).split("`").forEach(function (part, i) {
      el.appendChild(make(i % 2 ? "code" : "span", i % 2 ? "rp-code" : "")).textContent = part;
    });
    rpEl("rp-ref").textContent = ref || "";
    rpEl("rp-ref-row").hidden = !ref;
    rpEl("rp-copy").textContent = t("ui.btn.copy");
    rpEl("rp-copy-hint").hidden = true;
    rpEl("rp-done").textContent = t(retry ? "ui.btn.try_again" : "ui.btn.done");
    rpSync();
  }

  function rpPanel(key) {
    var p = RP_PANELS[key];
    rpResult(t(p[0]), t(p[1], RP_PANEL_PARAMS[key]), false, null, key === "build");
  }

  function rpRefused(status, d) {
    if (status === 401) {
      handleFetchError({ authFailed: true });
    } else if (status === 403 && d.error === "private_only") {
      rpPanel("group");
    } else if (status === 403) {
      if (settingsData) { settingsData.can_report = false; }
      renderReport();
      rpPanel("owner");
    } else if (status === 409 && d.error === "no_owner") {
      rpPanel("noowner");
    } else {
      return false;
    }
    return true;
  }

  function rpLoad(after) {
    var seq = ++rp.seq, epoch = chatEpoch;
    rp.draft = rp.report = rp.result = null;
    rp.open = {};
    rp.all = false;
    rpEl("rp-form").hidden = rpEl("rp-hero").hidden = false;
    rpEl("rp-result").hidden = true;
    rpEl("rp-body").hidden = true;
    rpStatus("");
    skeleton(rpEl("rp-facts"), 3, "skel-row");
    rpSync();
    function stale() { return seq !== rp.seq || epoch !== chatEpoch; }
    rpPost("/api/report/draft", {}).then(function (r) {
      if (stale()) { return; }
      var d = r.data;
      if (r.status === 200 && d.draft && d.report) {
        rp.draft = d.draft;
        rp.report = d.report;
        rp.areas = d.areas || [];
        rp.max = d.note_max || 500;
        rpFacts();
        rpErrors();
        rpToggles();
        rpEl("rp-body").hidden = false;
        rpOnInput();
        rpStatus(after);
      } else if (!rpRefused(r.status, d)) {
        rpPanel("build");
      }
    }, function () { if (!stale()) { rpPanel("build"); } });
  }

  function openReport() {
    if (rp.noteEpoch !== chatEpoch) { rp.note = ""; }
    rpEl("rp-note").value = rp.note;
    rp.sending = false;
    rp.result = null;
    showView("report");
    rpLoad();
    rpOnInput();
  }

  // ---- usage (roadmap 8.131) -------------------------------------------
  // Plan limits and tokens. Every sentence and number arrives rendered
  // from GET /api/usage (the daemon's clock, the viewer's language), so
  // the page only lays it out, with textContent.
  var usageSeq = 0;
  var USAGE_TIMEOUT_MS = 30000;

  function usageText(host, cls, text, tag) {
    if (!text) { return null; }
    var el = make(tag || "p", cls);
    el.textContent = plain(text);
    host.appendChild(el);
    return el;
  }

  function usageTable(host, title, columns, rows, ltrLabels) {
    if (!rows || !rows.length) { return; }
    if (title) { usageText(host, "sect-title", title, "h3"); }
    var table = make("div", "utable");
    var head = make("div", "utable-row utable-head");
    (columns || []).forEach(function (c, i) {
      var cell = make("span", i ? "utable-num" : "utable-label");
      cell.textContent = plain(c);
      head.appendChild(cell);
    });
    table.appendChild(head);
    rows.forEach(function (r) {
      var row = make("div", "utable-row");
      var label = make("span", "utable-label");
      label.textContent = plain(r.label);
      if (ltrLabels) { setAttr(label, "dir", "ltr"); }   // a model id
      row.appendChild(label);
      (r.cells || []).forEach(function (c) {
        var cell = make("span", "utable-num");
        cell.textContent = String(c);
        row.appendChild(cell);
      });
      table.appendChild(row);
    });
    host.appendChild(table);
  }

  // A weekday's short name in the page's language ("Mon", "lun."), or ""
  // where Intl is missing. day is YYYY-MM-DD, a local date.
  function weekdayName(day, code, style) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(day || ""));
    if (!m || typeof Intl === "undefined" || !Intl.DateTimeFormat) { return ""; }
    try {
      return new Intl.DateTimeFormat(code || "en", { weekday: style || "short" })
        .format(new Date(+m[1], +m[2] - 1, +m[3], 12));
    } catch (e) { return ""; }
  }

  // The 7-day chart: one bar per day, oldest first in reading order (so it
  // mirrors in a right-to-left page), input + output tokens, the tallest
  // day sets the scale, today in the accent colour, a zero day a stub.
  var CHART_PX = 96;          // the tallest bar's height
  function usageChart(host, tok, code) {
    var days = tok.chart || [];
    if (!days.length) { return; }
    var max = 0;
    days.forEach(function (c) { max = Math.max(max, Number(c.value) || 0); });
    var box = make("div", "uchart");
    var plot = make("div", "uchart-plot");
    setAttr(plot, "role", "img");
    if (tok.chart_aria) { setAttr(plot, "aria-label", plain(tok.chart_aria)); }
    var labels = make("div", "uchart-days");
    setAttr(labels, "aria-hidden", "true");
    var marks = [];           // [label, its first text, its weekday, day, today]
    days.forEach(function (c) {
      var v = Math.max(0, Number(c.value) || 0);
      var col = make("div", c.today ? "uchart-col is-today" : "uchart-col");
      var val = make("span", "uchart-val");
      val.textContent = String(c.text === undefined || c.text === null ? v : c.text);
      var bar = make("span", v > 0 ? "uchart-bar" : "uchart-bar is-zero");
      var h = max > 0 ? Math.round(v / max * CHART_PX) : 0;
      setAttr(bar, "style", "height:" + (v > 0 ? Math.max(3, h) : 2) + "px");
      col.appendChild(val);
      col.appendChild(bar);
      plot.appendChild(col);
      var name = weekdayName(c.day, code, "short");
      var lab = make("span", c.today ? "uchart-day is-today" : "uchart-day");
      var first = c.today && c.label ? plain(c.label) : name;
      lab.appendChild(make("span")).textContent = first;
      labels.appendChild(lab);
      marks.push([lab, first, name, c.day, !!(c.today && c.label)]);
    });
    box.appendChild(plot);
    box.appendChild(labels);
    host.appendChild(box);
    chartFit = function () { fitChartLabels(marks, code); };
    chartFit();
    usageText(host, "sect-note uchart-note", tok.chart_note);
  }

  // "Today" where it fits under its bar, else the weekday. Weekdays too
  // long for a narrow screen (Persian, 320px) all take their narrow form.
  // A word fits when it leaves a little air on each side of its slot. Run
  // again when the page changes width (rotation, Telegram expanding it).
  var chartFit = null;
  function fitChartLabels(marks, code) {
    var over = function (el) {
      var word = el.firstChild;
      return !!word && word.offsetWidth > el.clientWidth - 4;
    };
    var put = function (el, text) { el.firstChild.textContent = text; };
    var names = [];
    marks.forEach(function (m) { put(m[0], m[1]); });
    marks.forEach(function (m) {
      if (!m[4]) { names.push(m); return; }
      if (m[2] && over(m[0])) { put(m[0], m[2]); names.push(m); }
    });
    if (names.some(function (m) { return over(m[0]); })) {
      names.forEach(function (m) { put(m[0], weekdayName(m[3], code, "narrow")); });
    }
  }
  if (typeof window.addEventListener === "function") {
    window.addEventListener("resize", function () {
      if (chartFit && currentView.type === "usage") { chartFit(); }
    });
  }

  function renderUsage(d) {
    var host = document.getElementById("usage-body");
    host.innerHTML = "";
    chartFit = null;            // set again when this reading draws a chart
    var plan = d.plan || {};
    if (plan.shown) {
      usageText(host, "sect-title", plan.title, "h3");
      (plan.logins || []).forEach(function (login) {
        var card = make("div", "usage-card");
        usageText(card, "usage-name", login.name);
        (login.windows || []).forEach(function (w) {
          usageText(card, "usage-line", w.line);
          if (w.state !== "reset") {
            var bar = make("div", "ubar");
            var pct = Math.max(0, Math.min(100, Number(w.pct) || 0));
            // Near the limit, in the amber of "needs you": the server
            // decides (`near`, one rule with the busy card's note).
            var fill = make("div", w.near ? "ubar-fill is-near" : "ubar-fill");
            setAttr(fill, "style", "--pct:" + pct);
            bar.appendChild(fill);
            card.appendChild(bar);
          }
          usageText(card, "usage-sub", w.reset);
        });
        usageText(card, "usage-sub", login.fresh);
        usageText(card, "usage-sub", login.note);
        host.appendChild(card);
      });
      usageText(host, "sect-note", plan.note);
      usageText(host, "sect-note", plan.empty);
    }
    var tok = d.tokens || {};
    usageText(host, "sect-title", tok.title, "h3");
    if (tok.empty) {
      usageText(host, "sect-note", tok.empty);
    } else {
      usageChart(host, tok, (d.ui && d.ui.code) || L.code);
      usageTable(host, "", tok.columns, tok.rows, false);
      usageTable(host, tok.days_title, tok.columns, tok.days, false);
      usageTable(host, tok.models_title, tok.columns, tok.models, true);
    }
    usageText(host, "sect-note", tok.note);
  }

  // The Usage tab is there for everyone: /api/usage alone decides who
  // reads numbers. A 403 (not the owner or an admin here) and a failed
  // fetch both stay on the tab with a line saying so, never a notice.
  function usageMessage(key, retry) {
    var host = document.getElementById("usage-body");
    host.innerHTML = "";
    usageText(host, "sect-note usage-msg", t(key));
    if (retry) {
      var btn = host.appendChild(make("button", "primary tonal usage-retry"));
      btn.textContent = t("ui.btn.try_again");
      btn.addEventListener("click", function () { openUsage(); });
    }
  }

  function openUsage() {
    var host = document.getElementById("usage-body");
    host.innerHTML = "";
    usageText(host, "sect-note", t("ui.shell.loading"));
    showView("usage");
    var seq = ++usageSeq;
    var stale = function () { return seq !== usageSeq || currentView.type !== "usage"; };
    // A server that never answers (or stalls mid-body) ends as a failure
    // too (a line and Try again), not as Loading forever.
    var ctl = typeof AbortController === "function" ? new AbortController() : null;
    new Promise(function (resolve, reject) {
      var timer = setTimeout(function () {
        if (ctl) { try { ctl.abort(); } catch (e) { /* gone */ } }
        reject(new Error("timeout"));
      }, USAGE_TIMEOUT_MS);
      fetch("/api/usage", { cache: "no-store", headers: authHeaders(),
                            signal: ctl ? ctl.signal : undefined }).then(function (res) {
        if (res.status === 401) {
          var authErr = new Error("auth");
          authErr.authFailed = true;
          throw authErr;
        }
        if (!res.ok) {
          var httpErr = new Error("HTTP " + res.status);
          httpErr.httpStatus = res.status;
          throw httpErr;
        }
        return res.json();
      }).then(function (d) { clearTimeout(timer); resolve(d); },
              function (e) { clearTimeout(timer); reject(e); });
    })
      .then(function (d) {
        if (stale()) { return; }
        if ((d && d.ui) || L.code !== "en") { setUi(d && d.ui); }
        renderUsage(d || {});
      }, function (err) {
        if (stale()) { return; }
        if (err && err.authFailed) { handleFetchError(err); return; }
        if (err && err.httpStatus === 403) {
          usageMessage("ui.usage.admins_only", false);
        } else {
          usageMessage("ui.usage.load_failed", true);   // away, 5xx, bad body
        }
      });
  }

  function rpOutcome(d) {
    var line = d.line ? String(d.line) : t(RP_TRY);
    if (d.retry) { rpStatus(line, 1); return; }
    haptic("notify", d.outcome === "sent" ? "success" : "error");
    rp.draft = null;
    rp.note = "";
    if (d.outcome === "sent") {
      rpResult(t(RP_TITLES.sent), t("ui.report.thanks"), true, d.reference);
    } else {
      rpResult(t(RP_TITLES[d.outcome] || "ui.report.not_sent"), line);
    }
  }

  function rpSend() {
    if (!rpCanSend()) { return; }
    var epoch = chatEpoch;
    var body = { draft: rp.draft, note: rpNote() };
    rp.sending = true;
    rpStatus("");
    rpSync();
    rpPost("/api/report/send", body).then(function (r) {
      if (epoch !== chatEpoch) { return; }
      var d = r.data, s = r.status;
      rp.sending = false;
      rpSync();
      if (s === 200) {
        rpOutcome(d);
      } else if (rpRefused(s, d)) {
        return;
      } else if (s === 410) {
        rpLoad(t("ui.report.stale"));
      } else if (s === 409) {
        rpStatus(t("ui.report.still_sending"));
      } else if (s === 422 && d.error === "note_changed") {
        rpEl("rp-note").value = String(d.note || "");
        rpOnInput();
        rpStatus(t("ui.report.tidied"));
      } else if (s === 422) {
        rpStatus(t("ui.report.bad_note"), 1);
      } else if (s === 429) {
        rpStatus(t("ui.report.too_many"), 1);
      } else {
        rpStatus(t(RP_TRY));
      }
    }, function () {
      if (epoch !== chatEpoch) { return; }
      rp.sending = false;
      rpSync();
      rpStatus(t(RP_LATER));
    });
  }

  function rpDone() {
    if (rp.result && rp.result.retry) { rpLoad(); } else { showGrid(); }
  }

  function rpCopy() {
    var ref = rpEl("rp-ref"), cb = typeof navigator !== "undefined" && navigator.clipboard;
    function fallback() {
      try { window.getSelection().selectAllChildren(ref); } catch (e) { /* no selection API */ }
      rpEl("rp-copy-hint").hidden = false;
    }
    if (!cb || typeof cb.writeText !== "function") { fallback(); return; }
    cb.writeText(ref.textContent).then(function () {
      rpEl("rp-copy").textContent = t("ui.btn.copied");
      haptic("notify", "success");
      showNotice(t("ui.report.copied"), "ok");
    }, fallback);
  }

  rpEl("report-open").addEventListener("click", openReport);
  rpEl("rp-note").addEventListener("input", rpOnInput);
  rpEl("rp-send").addEventListener("click", rpSend);
  rpEl("rp-done").addEventListener("click", rpDone);
  rpEl("rp-copy").addEventListener("click", rpCopy);
  rpEl("rp-more-btn").addEventListener("click", function () { rp.more = !rp.more; rpToggles(); });
  rpEl("rp-exact-btn").addEventListener("click", function () { rp.exact = !rp.exact; rpToggles(); });

  // ---- updates (admin only) -------------------------------------------
  // As /update in chat (8.43): Check, then ONE Update button. The offer
  // comes from the server's update_offer(). The card is first on the
  // Settings tab: its name and the running version, and a quiet Check for
  // updates at the row's end. Opening the tab checks by itself (at most
  // every UPDATE_AUTO_MS, never during a job or a restart); the big
  // button appears only when there is something to do. Shown only with
  // `can_update`; the server enforces it.

  var updatesData = null;     // GET /api/update payload: { job }
  var updatesCheck = null;    // POST /api/update/check result, or null
  var updatesChecking = false;
  var updatesTimer = null;
  // The tab was just opened: the next answer of GET /api/update may check.
  var updatesAutoWanted = false;
  // When the last check was asked (Date.now()), automatic or tapped.
  var updatesLastCheck = 0;
  var UPDATE_AUTO_MS = 10 * 60 * 1000;
  var UPDATE_TERMINAL = { done: 1, failed: 1, cancelled: 1, restart_scheduled: 1 };
  // A running job's step in words, by its phase id (an unknown one shows its id).
  var UPDATE_PHASES = { starting: "ui.update.job.starting",
                        claude_updating: "ui.update.job.claude_updating",
                        upgrading: "ui.update.job.upgrading",
                        verifying: "ui.update.job.verifying" };

  // A dedicated fetch, NOT apiFetch: a 401/403 here means "you are not the
  // admin" and must hide this block - apiFetch would turn it into the
  // terminal "session expired" state for the whole app.
  // `timeoutMs`: give up (reject) past it, whether or not the fetch ever
  // settles, aborting it where AbortController exists.
  function updatesFetch(path, method, body, timeoutMs) {
    var ctl = timeoutMs && typeof AbortController === "function" ? new AbortController() : null;
    var headers = authHeaders();
    var opts = { method: method || "GET", headers: headers };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    if (ctl) { opts.signal = ctl.signal; }
    var asked = fetch(path, opts).then(function (res) {
      if (res.status === 401 || res.status === 403) {
        var err = new Error("forbidden");
        err.forbidden = true;
        throw err;
      }
      return res.json().then(function (data) {
        return { ok: res.ok, status: res.status, data: data };
      });
    });
    if (!timeoutMs) { return asked; }
    return new Promise(function (resolve, reject) {
      var timer = setTimeout(function () {
        if (ctl) { try { ctl.abort(); } catch (e) { /* gone */ } }
        reject(new Error("timeout"));
      }, timeoutMs);
      asked.then(function (r) { clearTimeout(timer); resolve(r); },
                 function (e) { clearTimeout(timer); reject(e); });
    });
  }

  function stopUpdatesPoll() {
    if (updatesTimer) { clearTimeout(updatesTimer); updatesTimer = null; }
  }

  function hideUpdates() {
    updatesData = null;
    updatesCheck = null;
    stopUpdatesPoll();
    document.getElementById("updates-block").hidden = true;
  }

  // A running job is asked about every 3 s. A poll that fails (no network,
  // the tunnel's error page, no answer within UPDATE_POLL_TIMEOUT_MS) is
  // tried again, each gap twice the last up to UPDATE_POLL_MAX_MS, never
  // dropped: one lost poll used to freeze the view on the last step. Right
  // before a restart (`afterInstall`) aipager may restart within one poll,
  // too fast for the page to see `restart_scheduled`, so a failed poll there
  // starts the restart watch, which knows a dead host. A network outage of
  // a few seconds there can end on "reopen the app" with nothing restarted;
  // Check for updates or reopening shows the truth, and those steps are short.
  var UPDATE_POLL_MS = 3000;
  var UPDATE_POLL_MAX_MS = 15000;
  var UPDATE_POLL_TIMEOUT_MS = 6000;
  var updatesRetryMs = UPDATE_POLL_MS;

  // Restart now's check of the installed version, or the Update job past
  // its install (`installed` set, any wait for idle sessions over). Never
  // `waiting_for_idle`: that can last minutes with no restart coming.
  function afterInstall(job) {
    return job.phase === "verifying" || (job.phase === "upgrading" && !!job.installed);
  }

  function keepPollingUpdates(delay) {
    stopUpdatesPoll();
    if (currentView.type === "settings" && document.visibilityState !== "hidden") {
      updatesTimer = setTimeout(loadUpdates, delay);
    }
  }

  function loadUpdates() {
    stopUpdatesPoll();
    var auto = updatesAutoWanted;
    updatesAutoWanted = false;
    if (!settingsData || !settingsData.can_update) { hideUpdates(); return; }
    var epoch = chatEpoch;
    var known = updatesData;                     // what the view shows now
    updatesFetch("/api/update", undefined, undefined, UPDATE_POLL_TIMEOUT_MS)
      .then(function (r) {
        if (epoch !== chatEpoch) { return; }     // asked in the chat left behind
        if (!r.ok) { updatesPollFailed(known); return; }
        updatesRetryMs = UPDATE_POLL_MS;
        updatesData = r.data;
        renderUpdates();
        var job = updatesData.job;
        if (job && !UPDATE_TERMINAL[job.phase]) { keepPollingUpdates(UPDATE_POLL_MS); }
        if (auto) { autoCheckUpdates(); }
      })
      .catch(function (err) {
        if (err && err.forbidden) { hideUpdates(); return; }
        if (epoch !== chatEpoch) { return; }
        updatesPollFailed(known);
      });
  }

  // A poll got no usable answer. Nothing to follow without a running job.
  function updatesPollFailed(known) {
    var job = known && known.job;
    if (!job || UPDATE_TERMINAL[job.phase]) { return; }
    if (afterInstall(job)) {
      beginRestartWatch(job, known);
      renderUpdates();
      return;
    }
    keepPollingUpdates(updatesRetryMs);
    updatesRetryMs = Math.min(updatesRetryMs * 2, UPDATE_POLL_MAX_MS);
  }

  function updateButton(label, onTap, className) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = className || "primary";
    b.textContent = label;
    b.addEventListener("click", onTap);
    return b;
  }

  function confirmThen(message, fn) {
    if (tg && typeof tg.showConfirm === "function") {
      try { tg.showConfirm(message, function (ok) { if (ok) { fn(); } }); return; }
      catch (e) { /* older client: fall through */ }
    }
    if (typeof window.confirm === "function") {
      if (window.confirm(message)) { fn(); }
      return;
    }
    fn();
  }

  // Opening the Settings tab checks by itself: not while a job runs or a
  // restart is watched (they have their own buttons), and not again within
  // UPDATE_AUTO_MS of the last check (the lookup goes online, and every
  // check counts against the viewer's write budget).
  function autoCheckUpdates() {
    var job = updatesData && updatesData.job;
    if (updatesChecking || restartWatch || (job && !UPDATE_TERMINAL[job.phase])) { return; }
    if (updatesLastCheck && Date.now() - updatesLastCheck < UPDATE_AUTO_MS) { return; }
    checkUpdates(true);
  }

  // `auto` (true only from autoCheckUpdates): a failure says nothing, the
  // card just goes back to its quiet row.
  function checkUpdates(auto) {
    if (updatesChecking) { return; }
    var quiet = auto === true;
    updatesChecking = true;
    updatesLastCheck = Date.now();
    updatesCheck = null;
    renderUpdates();
    var epoch = chatEpoch;
    updatesFetch("/api/update/check", "POST", {})
      .then(function (r) {
        updatesChecking = false;
        // Checked in the chat left behind: drop the answer, but take the
        // "Checking…" state off whatever the new chat's block shows.
        if (epoch !== chatEpoch) { renderUpdates(); return; }
        if (r.ok && r.data && r.data.check) {
          updatesCheck = r.data.check;
          // The check speaks for the installed version now; the banner's
          // hooks notice (no lookup) stays.
          var prev = updatesData || {};
          var kept = prev.waiting;
          // The running version and whether this page's address survives a
          // restart stay known, for a restart watch started from here.
          updatesData = { job: r.data.job || null,
                          waiting: kept && kept.source === "hooks" ? kept : null,
                          version: prev.version,
                          url_changes_on_restart: prev.url_changes_on_restart };
        } else if (r.status === 409) {
          if (!quiet) { showNotice(t("ui.update.running"), "err"); }
          loadUpdates();
        } else if (quiet) {
          // An automatic check that got no answer: nothing to say.
        } else if (r.status === 429) {
          showNotice(t("ui.update.too_many"), "err");
        } else if (r.status === 503) {
          showNotice(t("ui.update.shutting_down"), "err");
        } else {
          showNotice(t("ui.update.check_failed"), "err");
        }
        renderUpdates();
      })
      .catch(function (err) {
        updatesChecking = false;
        if (err && err.forbidden) { hideUpdates(); return; }
        if (!quiet) { showNotice(t("ui.update.unreachable"), "err"); }
        renderUpdates();
      });
  }

  function postUpdate(action, body) {
    updatesFetch("/api/update/" + encodeURIComponent(action), "POST",
                 body === undefined ? {} : body)
      .then(function (r) {
        if (r.status === 409) {
          var why = (r.data && r.data.error) || "conflict";
          if (why === "check_expired" || why === "offer_changed") {
            showNotice(t("ui.update.stale"), "err");
          } else {
            showNotice(t(why === "update_in_progress"
              ? "ui.update.running" : "ui.update.finished"), "err");
          }
        } else if (r.status === 503 && r.data && r.data.error === "shutting_down") {
          showNotice(t("ui.update.shutting_down"), "err");
        } else if (r.status === 429) {
          showNotice(t("ui.update.too_many"), "err");
        } else if (!r.ok) {
          showNotice(t("ui.update.start_failed"), "err");
        }
        // A started (or refused) update voids the check it came from.
        if (action === "start" || action === "restart") { updatesCheck = null; }
        // The job it started, so a lost first poll is retried, not dropped.
        if (r.ok && r.data && r.data.job) {
          var base = updatesData || {}, merged = {};
          for (var key in base) {
            if (Object.prototype.hasOwnProperty.call(base, key)) { merged[key] = base[key]; }
          }
          merged.job = r.data.job;
          updatesData = merged;
        }
        loadUpdates();
      })
      .catch(function (err) {
        if (err && err.forbidden) { hideUpdates(); return; }
        showNotice(t("ui.update.unreachable"), "err");
      });
  }

  function setLine(id, text) {
    var el = document.getElementById(id);
    el.textContent = text || "";
    el.hidden = !text;
  }

  // ---- the restart after an aipager update (roadmap 8.45) --------------
  // No countdown: a loading state until the NEW daemon answers with the
  // version the job installed. The old daemon goes away mid-watch, so a
  // failed fetch or an error page (the tunnel's 502) means "not back yet".
  // A managed quick tunnel gets a new hostname every run: once the old
  // one is gone this page can never reach the new daemon, so it says so
  // instead of spinning.
  // About 2 minutes, but never before the old daemon's own watchdog (5 s
  // delay + 120 s, update_flow.RESTART_WATCHDOG_SECONDS) can have said the
  // restart did not happen, plus one full poll interval.
  var RESTART_GIVE_UP_MS = 140000;
  var RESTART_POLL_FIRST_MS = 1500;
  var RESTART_POLL_MAX_MS = 8000;
  // Polls, after the new version answered, to wait for its re-adopted count.
  var RESTART_COUNT_POLLS = 3;
  // One poll's limit. A fetch to a quick tunnel's dead hostname can hang
  // rather than fail (a phone's WebView, 2026-10-15): past this the poll
  // counts as "down", whether or not the fetch ever settles. (Without
  // AbortController a timed-out fetch is left to hang; it is ignored.)
  var RESTART_POLL_TIMEOUT_MS = 6000;
  var restartWatch = null;

  function beginRestartWatch(job, data) {
    if (restartWatch && restartWatch.jobId === job.id) { return; }
    stopRestartWatch();
    var inst = job.installed || {};
    restartWatch = {
      jobId: job.id, to: String(inst.to || ""),
      from: String(inst.from || (data && data.version) || ""),
      urlChanges: !!(data && data.url_changes_on_restart),
      startedAt: Date.now(), delay: RESTART_POLL_FIRST_MS, timer: null,
      state: "restarting", version: "", restarted: null, countPolls: 0, downs: 0,
      done: false, watchdog: null, pollTimer: null, ctl: null
    };
    var w = restartWatch;
    // The give-up, on its own clock: it ends the watch on time even while
    // a poll never settles.
    w.watchdog = setTimeout(function () {
      w.watchdog = null;
      if (restartWatch !== w || w.done) { return; }
      restartGiveUp(w);
    }, RESTART_GIVE_UP_MS);
    scheduleRestartPoll(w);
  }

  function restartGiveUp(w) {
    endRestartWatch(w, w.state === "updated" ? "updated" : (w.urlChanges ? "reopen" : "slow"));
  }

  // Cancels every timer of the watch and the poll in flight.
  function clearRestartTimers(w) {
    if (w.timer) { clearTimeout(w.timer); }
    if (w.watchdog) { clearTimeout(w.watchdog); }
    if (w.pollTimer) { clearTimeout(w.pollTimer); }
    if (w.ctl) { try { w.ctl.abort(); } catch (e) { /* gone */ } }
    w.timer = w.watchdog = w.pollTimer = w.ctl = null;
  }

  function stopRestartWatch() {
    if (restartWatch) { restartWatch.done = true; clearRestartTimers(restartWatch); }
    restartWatch = null;
  }

  function scheduleRestartPoll(w) {
    w.timer = setTimeout(function () { restartPoll(w); }, w.delay);
    w.delay = Math.min(Math.round(w.delay * 1.5), RESTART_POLL_MAX_MS);
  }

  function endRestartWatch(w, state) {
    w.state = state;
    w.done = true;
    clearRestartTimers(w);
    renderUpdates();
  }

  function restartPoll(w) {
    if (restartWatch !== w || w.done) { return; }
    w.timer = null;
    var ctl = typeof AbortController === "function" ? new AbortController() : null;
    var over = false;
    var finish = function (r) {
      if (over) { return; }
      over = true;
      if (w.pollTimer) { clearTimeout(w.pollTimer); }
      w.pollTimer = w.ctl = null;
      restartPolled(w, r);
    };
    w.ctl = ctl;
    w.pollTimer = setTimeout(function () {
      w.pollTimer = null;
      if (ctl) { try { ctl.abort(); } catch (e) { /* gone */ } }
      finish({ kind: "down" });
    }, RESTART_POLL_TIMEOUT_MS);
    fetch("/api/update", { method: "GET", cache: "no-store", headers: authHeaders(),
                           signal: ctl ? ctl.signal : undefined })
      .then(function (res) {
        if (res.status === 401 || res.status === 403) { return { kind: "refused" }; }
        if (!res.ok) { return { kind: "down" }; }
        return res.json().then(function (d) { return { kind: "up", data: d }; },
                               function () { return { kind: "down" }; });
      }, function () { return { kind: "down" }; })
      .then(finish);
  }

  function restartPolled(w, r) {
    if (restartWatch !== w || w.done) { return; }
    // A refused sign-in: the page's initData is too old (5 min).
    if (r.kind === "refused") { endRestartWatch(w, "refused"); return; }
    if (r.kind === "down") {
      // Twice in a row, so one flaky fetch is not taken for the restart.
      w.downs += 1;
      if (w.urlChanges && w.downs >= 2) { endRestartWatch(w, "reopen"); return; }
    } else {
      w.downs = 0;
      if (restartAnswered(w, r.data)) { return; }
    }
    if (Date.now() - w.startedAt >= RESTART_GIVE_UP_MS) { restartGiveUp(w); return; }
    scheduleRestartPoll(w);
  }

  // True when the watch is over (or handed back to the job view).
  function restartAnswered(w, d) {
    var job = (d && d.job) || null;
    if (job && job.id === w.jobId) {
      if (job.phase === "restart_scheduled") { return false; }   // the old daemon, still up
      // The old daemon gave up on the restart, or never began one (a lost
      // poll while verifying): show what the job says, and keep following
      // a job that still runs.
      stopRestartWatch();
      updatesData = d;                 // whole, so a later watch knows the tunnel
      renderUpdates();
      if (!UPDATE_TERMINAL[job.phase]) { keepPollingUpdates(UPDATE_POLL_MS); }
      return true;
    }
    // A daemon that does not know this job: the new one. Its version is
    // the card's head's from here.
    updatesData = { job: job, version: d && d.version };
    w.version = String((d && d.version) || "");
    var done = d && d.restarted;
    if (done && (!w.to || done.to === w.to)) { w.restarted = done; }
    var arrived = w.to ? w.version === w.to : (w.version !== "" && w.version !== w.from);
    if (!arrived) { endRestartWatch(w, "other"); return true; }
    if (w.restarted || w.countPolls >= RESTART_COUNT_POLLS) {
      endRestartWatch(w, "updated");
      return true;
    }
    // Back on the new version; its re-adopted count follows a moment later.
    w.countPolls += 1;
    if (w.state !== "updated") { w.state = "updated"; renderUpdates(); }
    return false;
  }

  function restartText(w) {
    if (w.state === "restarting") { return t("ui.update.restarting"); }
    if (w.state === "updated") {
      var version = w.version || w.to;
      var done = w.restarted;
      var text = done && typeof done.readopted === "number"
        ? tn("ui.update.updated_readopted", done.readopted, { version: version })
        : t("ui.update.updated", { version: version });
      if (done && done.missing && done.missing.length) {
        text += "\n" + t("ui.update.not_back", { names: joinList(done.missing) });
      }
      return text;
    }
    if (w.state === "other") {
      var running = w.version || t("ui.update.unknown_version");
      return w.to ? t("ui.update.other_not", { version: running, expected: w.to })
        : t("ui.update.other", { version: running });
    }
    if (w.state === "reopen") { return t("ui.update.reopen", { command: "/app" }); }
    if (w.state === "refused") { return t("ui.update.refused"); }
    return t("ui.update.slow");
  }

  function renderRestartWatch(jobEl, actions) {
    var w = restartWatch;
    jobEl.hidden = false;
    jobEl.innerHTML = "";
    var row = make("div", "restart-row");
    if (w.state === "restarting") {
      row.appendChild(make("span", "lamp lamp-sm lamp-work lamp-spin"));
    }
    var text = make("span", "restart-text");
    text.textContent = plain(restartText(w));
    row.appendChild(text);
    jobEl.appendChild(row);
    var ended = w.state === "reopen" || w.state === "slow" || w.state === "refused";
    if (ended && tg && typeof tg.close === "function") {
      actions.appendChild(updateButton(t("ui.btn.close_app"), function () {
        try { tg.close(); } catch (e) { /* stay open */ }
      }, "updates-again"));
    }
    if (w.state !== "restarting") {
      actions.appendChild(updateButton(t("ui.btn.check_updates"), function () {
        stopRestartWatch();
        checkUpdates();
      }, "updates-again"));
    }
  }

  function renderUpdates() {
    var block = document.getElementById("updates-block");
    if (!updatesData && !updatesChecking && !updatesCheck && !restartWatch) {
      block.hidden = true;
      return;
    }
    block.hidden = false;
    var job = (updatesData && updatesData.job) || null;
    var running = job && !UPDATE_TERMINAL[job.phase];
    if (job && job.phase === "restart_scheduled") { beginRestartWatch(job, updatesData); }
    renderUpdatesHead(running);

    var jobEl = document.getElementById("updates-job");
    var actions = document.getElementById("updates-actions");
    var linesEl = document.getElementById("updates-lines");
    actions.innerHTML = "";
    linesEl.innerHTML = "";
    setLine("updates-source", "");
    setLine("updates-restart", "");
    setLine("updates-summary", "");
    setLine("updates-banner", "");
    if (restartWatch) { renderRestartWatch(jobEl, actions); return; }
    // Installed and waiting for a restart, or hooks already on a newer
    // aipager: one line, while no job runs.
    var waiting = (updatesData && updatesData.waiting) || null;
    var banner = "";
    if (waiting && !running) {
      banner = waiting.source === "hooks"
        ? t("ui.update.hooks_banner", { version: waiting.version, running: waiting.running })
        : t("ui.update.waiting_banner", { version: waiting.version });
    }
    setLine("updates-banner", banner);
    if (job) {
      jobEl.hidden = false;
      var lines = [];
      if (job.phase === "waiting_for_idle") {
        lines.push(t("ui.update.job.waiting_idle"));
      } else if (job.phase === "gate_timeout") {
        lines.push(t("ui.update.job.gate_timeout"));
      } else if (running) {
        lines.push(UPDATE_PHASES[job.phase] ? t(UPDATE_PHASES[job.phase])
          : t("ui.update.job.working_phase", { phase: job.phase.replace(/_/g, " ") }));
      }
      if (job.summary) { lines.push(plain(job.summary)); }
      (job.blockers || []).forEach(function (b) { lines.push("• " + plain(b)); });
      jobEl.textContent = lines.join("\n");
    } else {
      jobEl.hidden = true;
      jobEl.textContent = "";
    }

    if (running) {
      var id = job.id;
      if (job.phase === "gate_timeout") {
        actions.appendChild(updateButton(t("ui.btn.wait_more"), function () {
          postUpdate("wait-more", { job_id: id });
        }));
      }
      if (job.phase === "waiting_for_idle" || job.phase === "gate_timeout") {
        actions.appendChild(updateButton(t("ui.btn.restart_now"), function () {
          confirmThen(t("ui.update.restart_now_confirm"),
                      function () { postUpdate("restart-now", { job_id: id }); });
        }));
        actions.appendChild(updateButton(t("ui.btn.cancel"), function () {
          postUpdate("cancel", { job_id: id });
        }));
      }
      return;
    }

    // Restart now, once: from the banner, a check that found the update
    // installed and waiting, or a finished update that offers it.
    var restartOffer = !!banner || !!(updatesCheck && updatesCheck.restart_offer)
      || !!(job && job.phase === "done" && job.can_restart);
    if (restartOffer) {
      actions.appendChild(updateButton(t("ui.btn.restart_now"), function () {
        confirmThen(t("ui.update.restart_confirm"), function () { postUpdate("restart"); });
      }));
    }
    if (!updatesCheck) { return; }              // the head's Check for updates
    var check = updatesCheck;
    if (check.up_to_date) {
      // Nothing to do: one quiet line, no button.
      setLine("updates-summary", plain(check.summary || t("ui.update.up_to_date")));
      return;
    }
    (check.lines || []).forEach(function (line) {
      var row = document.createElement("div");
      row.className = "updates-row";
      row.textContent = plain(line);
      linesEl.appendChild(row);
    });
    setLine("updates-source", plain([check.source].concat(check.notes || [])
      .filter(function (t) { return !!t; }).join("\n")));
    // The restart note comes only with an offered aipager update; the
    // steps to restart by hand only with an installed one waiting.
    setLine("updates-restart", plain(check.restart || check.steps || ""));
    var offer = check.offer;
    if (offer && offer.kind) {
      var kind = offer.kind;
      actions.appendChild(updateButton(offer.label, function () {
        var go = function () { postUpdate("start", { kind: kind }); };
        if (kind === "claude") { go(); return; }
        // What the job will end with: Restart now (in place), the steps
        // to restart by hand (restart_auto false), or its own restart. A
        // payload without restart_auto keeps the automatic text.
        var confirmKey = check.restart_in_place === true ? "ui.update.offer_confirm_manual"
          : check.restart_auto === false ? "ui.update.offer_confirm_steps"
          : "ui.update.offer_confirm";
        confirmThen(t(confirmKey, { offer: offer.label }), go);
      }));
      return;
    }
    setLine("updates-summary", plain(check.summary || t("ui.update.up_to_date")));
  }

  // The card's head: the running version, and Check for updates at the
  // row's end (hidden while a job runs or a restart is watched: they have
  // their own buttons). While a check is asked it reads Checking… and its
  // arrows turn.
  function renderUpdatesHead(running) {
    var version = updatesData && updatesData.version;
    setLine("updates-version", version ? "v" + String(version) : "");
    var btn = document.getElementById("updates-check");
    btn.hidden = !!(running || restartWatch);
    btn.disabled = updatesChecking;
    btn.classList.toggle("is-checking", updatesChecking);
    document.getElementById("updates-check-label").textContent =
      updatesChecking ? t("ui.btn.checking") : t("ui.btn.check_updates");
  }


  // ---- new session ----------------------------------------------------

  var newOptions = null;      // /api/session-options payload
  // prefs: only fields the operator diverged on. folderOpen is NOT `cwd`:
  // the folder is created inside the selection, which must stay a real
  // directory. folderError/folderBusy keep the reveal's note a pure
  // function of state.
  var newState = {
    model: "", cwd: "", mode: "auto", modePicked: false, prefs: {},
    folderOpen: false, folderError: "", folderBusy: false,
    // "" = Claude Code's default; starts on the chat's New sessions effort.
    effort: "", effortPicked: false
  };
  // Sentinel for a typed model; chosenModel() resolves it.
  var MODEL_CUSTOM = "custom:free-text";
  // The server's rule (launch._VALID_MODEL), as a courtesy; a test keeps
  // them the same.
  var MODEL_RE = /^[A-Za-z0-9~][A-Za-z0-9._:\/@~,-]*(?:\[1m\])?$/;
  var CWD_NEW_FOLDER = "cwd:new-folder";
  // Set when a reveal opens, consumed by the next render: focusing on
  // every render would steal the keyboard.
  var pendingFocus = null;
  // The Model header's value node, updated per keystroke.
  var modelValueNode = null;

  function typedModel() {
    return document.getElementById("new-model-name").value.trim();
  }

  function chosenModel() {
    return newState.model === MODEL_CUSTOM ? typedModel() : newState.model;
  }

  // The Model header shows what was typed, not "Other model".
  function modelValueText() {
    if (newState.model === MODEL_CUSTOM) { return typedModel() || t("ui.new.not_set"); }
    var found = null;
    modelOptions().forEach(function (o) {
      if (o.value === newState.model) { found = o; }
    });
    return found ? found.label : "-";
  }

  function basename(path) {
    return path.split("/").filter(Boolean).pop() || path;
  }

  // The tail of a path identifies it; shown as a field prefix.
  function shortPath(path) {
    var parts = path.split("/").filter(Boolean);
    if (parts.length <= 2) { return path; }
    return "…/" + parts.slice(-2).join("/");
  }

  // Park a reveal before its host is cleared, keeping text and caret.
  function stashNode(id) {
    document.getElementById("node-stash")
      .appendChild(document.getElementById(id));
  }

  function modelOptions() {
    // "" = Claude Code's own default. Aliases carry a hint, not a version:
    // an alias is always the latest of its family.
    var opts = [{ value: "", label: t("ui.new.default"), help: t("ui.new.default_model_help") }];
    ((newOptions && newOptions.models) || []).forEach(function (m) {
      opts.push({ value: m.label, label: m.label, help: plain(m.hint || "") });
    });
    // The CLI accepts an alias or a full name, so the form does too.
    opts.push({
      value: MODEL_CUSTOM, label: t("ui.new.other_model"),
      help: t("ui.new.other_model_help", { example: "claude-opus-5" }), create: true
    });
    return opts;
  }

  function directoryOptions() {
    var dirs = (newOptions && newOptions.directories) || [];
    var defaultDir = (newOptions && newOptions.default_directory) || "";
    var opts = [];
    // The daemon's directory is in `dirs` under its real path; "Default"
    // stays only when there is nothing else.
    if (!dirs.length || !defaultDir) {
      opts.push({ value: "", label: t("ui.new.default"), help: t("ui.new.default_dir_help") });
    }
    dirs.forEach(function (d) {
      opts.push({ value: d, label: basename(d), help: d });
    });
    // Creating needs somewhere to create in, and permission to do it.
    if (dirs.length && newOptions && newOptions.can_create) {
      opts.push({
        value: CWD_NEW_FOLDER, label: t("ui.new.new_folder"),
        help: t("ui.new.new_folder_help"), create: true,
        active: newState.folderOpen
      });
    }
    return opts;
  }

  // Picking a directory or a model: one path for the group rows and the
  // quick chips, so a chip is exactly the same choice as its row.
  function pickCwd(value) {
    newState.cwd = value;
    newState.folderOpen = false;
    renderNewForm();
  }

  function pickModel(value) {
    newState.model = value;
    if (value === MODEL_CUSTOM) { pendingFocus = "new-model-name"; }
    renderNewForm();
  }

  // Directories matching a grid session, most recent first, at most four.
  function recentDirectories() {
    var dirs = (newOptions && newOptions.directories) || [];
    var rows = (lastGridData && lastGridData.sessions) || [];
    var seen = Object.create(null);
    var ranked = [];
    rows.slice().sort(function (a, b) {
      var x = a.last_active_seconds_ago;
      var y = b.last_active_seconds_ago;
      return (x === null || x === undefined ? Infinity : x) -
             (y === null || y === undefined ? Infinity : y);
    }).forEach(function (row) {
      dirs.forEach(function (d) {
        if (!seen[d] && row.project && basename(d) === row.project) {
          seen[d] = true;
          ranked.push(d);
        }
      });
    });
    return ranked.slice(0, 4);
  }

  function buildChips(host, caption, items) {
    host.innerHTML = "";
    host.hidden = !items.length;
    if (!items.length) { return; }
    var cap = make("span", "chips-cap");
    cap.textContent = caption;
    host.appendChild(cap);
    items.forEach(function (it) {
      var chip = make("button", "chip" + (it.active ? " is-active" : ""));
      chip.setAttribute("aria-pressed", it.active ? "true" : "false");
      if (it.hint) {
        chip.setAttribute("aria-label", it.label + ", " + it.hint);
        chip.setAttribute("title", it.hint);
      }
      chip.innerHTML = icon(it.icon);
      var main = make("span");
      main.textContent = it.label;
      main.setAttribute("dir", "ltr");     // a folder's or a model's name
      chip.appendChild(main);
      if (it.sub) {
        var sub = make("span", "chip-sub");
        sub.textContent = it.sub;
        chip.appendChild(sub);
      }
      chip.addEventListener("click", function () {
        haptic("select");
        it.pick();
      });
      host.appendChild(chip);
    });
  }

  // Quick chips for where and which model, from data already here.
  function renderChips() {
    buildChips(document.getElementById("new-cwd-chips"), t("ui.new.chips_recent"),
      recentDirectories().map(function (d) {
        return { icon: "folder", label: basename(d), active: newState.cwd === d,
                 pick: function () { pickCwd(d); } };
      }));
    buildChips(document.getElementById("new-model-chips"), t("ui.new.chips_suggested"),
      ((newOptions && newOptions.models) || []).filter(function (m) { return !!m.hint; })
        .map(function (m) {
          return { icon: "spark", label: m.label, hint: plain(m.hint),
                   active: newState.model === m.label,
                   pick: function () { pickModel(m.label); } };
        }));
  }

  // ---- structural render: rebuilds the option groups ------------------
  //
  // Split from refreshNewForm: typing once rebuilt every group.
  function renderNewForm() {
    var effortHost = document.getElementById("new-effort");
    effortHost.innerHTML = "";
    renderOptionGroup(effortHost, {
      key: "new:effort",
      title: t("ui.effort.title"),
      options: effortOptions(),
      current: newState.effort || "auto",
      ltr: true,
      rerender: renderNewForm,
      onPick: function (level) {
        if (level === (newState.effort || "auto")) { return; }
        newState.effort = level === "auto" ? "" : level;
        newState.effortPicked = true;
        renderNewForm();
      }
    });
    var modelOpts = modelOptions();
    var isCustomModel = newState.model === MODEL_CUSTOM;
    var models = document.getElementById("new-model");
    stashNode("new-model-reveal");
    models.innerHTML = "";
    modelValueNode = renderOptionGroup(models, {
      key: "new:model",
      title: t("ui.model.title"),
      options: modelOpts,
      ltr: true,
      current: newState.model,
      // What was typed, not the label of the row that let them type it.
      valueText: modelValueText(),
      reveal: isCustomModel
        ? { after: MODEL_CUSTOM, node: document.getElementById("new-model-reveal") }
        : null,
      rerender: renderNewForm,
      onPick: pickModel
    }).value;

    // The server's allow-list, the one validate_cwd checks.
    var dirOpts = directoryOptions();
    var dirs = document.getElementById("new-cwd");
    stashNode("new-folder-reveal");
    dirs.innerHTML = "";
    var currentDir = null;
    dirOpts.forEach(function (o) {
      if (o.value === newState.cwd) { currentDir = o; }
    });
    renderOptionGroup(dirs, {
      key: "new:cwd",
      title: t("ui.new.cwd_title"),
      options: dirOpts,
      ltr: true,
      current: newState.cwd,
      // The tag marks the daemon's own directory.
      defaultValue: (newOptions && newOptions.default_directory) || undefined,
      valueText: currentDir ? currentDir.label : "-",
      reveal: newState.folderOpen
        ? { after: CWD_NEW_FOLDER, node: document.getElementById("new-folder-reveal") }
        : null,
      rerender: renderNewForm,
      onPick: function (value) {
        if (value === CWD_NEW_FOLDER) {
          // An action: the selection stays, as the parent for the new folder.
          newState.folderOpen = !newState.folderOpen;
          if (newState.folderOpen) { pendingFocus = "new-folder-name"; }
          renderNewForm();
          return;
        }
        pickCwd(value);
      }
    });

    // Ask and Auto are everyone's; Full access is for admins.
    var canFull = !!(newOptions && newOptions.can_use_full);
    var modes = document.getElementById("new-mode");
    modes.innerHTML = "";
    renderOptionGroup(modes, {
      key: "new:mode",
      title: t("ui.new.mode_title"),
      options: [
        { value: "ask", label: t("ui.new.mode_ask"), help: t("ui.new.mode_ask_help") },
        { value: "auto", label: t("ui.new.mode_auto"), help: t("ui.new.mode_auto_help") },
        { value: "full", label: t("ui.new.mode_full"),
          help: t(canFull ? "ui.new.mode_full_help" : "ui.new.requires_admin") }
      ],
      current: newState.mode,
      rerender: renderNewForm,
      onPick: function (value) {
        if (value === "full" && !canFull) { return; }
        newState.mode = value;
        newState.modePicked = true;
        renderNewForm();
      }
    });
    document.getElementById("new-mode-note").hidden = canFull;

    // Reply-style settings, each tagged with the chat default.
    var prefsEl = document.getElementById("new-prefs");
    prefsEl.innerHTML = "";
    var schema = (newOptions && newOptions.schema) || [];
    var scopeDefaults = (newOptions && newOptions.scope_defaults) || {};
    schema.forEach(function (group) {
      var chosen = Object.prototype.hasOwnProperty.call(newState.prefs, group.field)
        ? newState.prefs[group.field]
        : scopeDefaults[group.field];
      renderOptionGroup(prefsEl, {
        key: "new:" + group.field,
        title: group.title,
        options: group.options,
        current: chosen,
        defaultValue: scopeDefaults[group.field],
        rerender: renderNewForm,
        onPick: function (value) {
          if (value === scopeDefaults[group.field]) {
            delete newState.prefs[group.field];    // back to inheriting
          } else {
            newState.prefs[group.field] = value;
          }
          renderNewForm();
        }
      });
    });

    renderChips();
    refreshNewForm();

    if (pendingFocus) {
      var focusEl = document.getElementById(pendingFocus);
      pendingFocus = null;
      if (focusEl && focusEl.focus) {
        try { focusEl.focus(); } catch (e) { /* older webview */ }
      }
    }
  }

  // ---- targeted refresh: no DOM rebuilt, safe to run per keystroke ----
  function refreshNewForm() {
    var canCreate = !!(newOptions && newOptions.can_create);
    var isCustomModel = newState.model === MODEL_CUSTOM;
    var typed = typedModel();
    var modelBad = isCustomModel && !!typed && !MODEL_RE.test(typed);

    // A disabled Create always shows a reason beside the field.
    if (modelValueNode) { modelValueNode.textContent = modelValueText(); }

    var modelNote = document.getElementById("new-model-note");
    if (modelBad) {
      modelNote.textContent = t("ui.new.model_pattern");
      modelNote.className = "reveal-note is-error";
    } else if (isCustomModel && !typed) {
      modelNote.textContent = t("ui.new.model_needed");
      modelNote.className = "reveal-note";
    } else {
      modelNote.textContent = "";
      modelNote.className = "reveal-note";
    }

    // The parent shown inside the field IS the current selection, so the
    // two cannot disagree.
    document.getElementById("new-folder-prefix").textContent =
      newState.cwd ? shortPath(newState.cwd) + "/" : "";
    var folderRaw = document.getElementById("new-folder-name").value;
    var folderInvalid = folderNameError(folderRaw);
    var folderBtn = document.getElementById("new-folder-create");
    folderBtn.disabled = !folderNameTrim(folderRaw) || !!folderInvalid || !newState.cwd ||
      !canCreate || newState.folderBusy;
    paintFolderBusy();
    // Read only, not disabled (keeps focus), while busy.
    document.getElementById("new-folder-name").readOnly = newState.folderBusy;

    // "Default" has no path, so it cannot be a parent: say so rather
    // than open a reveal onto a dead button.
    var folderNote = document.getElementById("new-folder-note");
    if (!newState.cwd) {
      folderNote.textContent = t("ui.new.pick_dir_first");
      folderNote.className = "reveal-note is-live";
    } else if (!canCreate) {
      folderNote.textContent = t("ui.new.folder_forbidden");
      folderNote.className = "reveal-note is-live";
    } else if (newState.folderError) {
      folderNote.textContent = newState.folderError;
      folderNote.className = "reveal-note is-live is-error";
    } else if (folderInvalid) {
      folderNote.textContent = folderInvalid;
      folderNote.className = "reveal-note is-live is-error";
    } else {
      folderNote.textContent = "";
      folderNote.className = "reveal-note is-live";
    }

    var name = document.getElementById("new-name").value.trim();
    var where = newState.cwd ? newState.cwd : t("ui.new.daemon_dir");
    // The summary must show a typed model: the one setting a keystroke
    // can get wrong unseen. One whole sentence per name and mode.
    var model = chosenModel();
    var summaries = name
      ? { ask: "ui.new.summary_named_ask", auto: "ui.new.summary_named_auto",
          full: "ui.new.summary_named_full" }
      : { ask: "ui.new.summary_ask", auto: "ui.new.summary_auto",
          full: "ui.new.summary_full" };
    document.getElementById("new-summary").textContent = t(
      summaries[newState.mode] || summaries.auto,
      { name: name, where: where, model: model || t("ui.new.cli_model") });

    var create = document.getElementById("new-create");
    create.disabled = submitting || !name || !canCreate ||
      (isCustomModel && (!typed || modelBad));
    syncMainButton();
  }

  // "Creating…" until the answer; applyStatic() repaints it too.
  function paintFolderBusy() {
    var folderBtn = document.getElementById("new-folder-create");
    folderBtn.textContent = t(newState.folderBusy ? "ui.new.creating" : "ui.new.create_folder");
    folderBtn.setAttribute("aria-busy", newState.folderBusy ? "true" : "false");
  }

  function openNewSession() {
    showView("new");
    document.getElementById("new-name-error").hidden = true;
    if (!newOptions) {
      skeleton(document.getElementById("new-model"), 1, "skel-row");
    }
    renderNewForm();
    var epoch = chatEpoch;
    apiFetch("/api/session-options")
      .then(function (data) {
        if (epoch !== chatEpoch) { return; }     // for the chat left behind
        newOptions = data;
        // Start on the mode /new would give this person (the chat's New
        // sessions setting, Auto unless it says otherwise), until they
        // pick one themselves.
        if (!newState.modePicked) {
          newState.mode = data.default_mode || "auto";
        }
        if (!newState.effortPicked) {
          newState.effort = data.default_effort || "";
        }
        if (newState.mode === "full" && !data.can_use_full) { newState.mode = "auto"; }
        // Select the directory a session would use anyway, so New folder
        // always has a parent.
        if (!newState.cwd && data.default_directory) {
          newState.cwd = data.default_directory;
        }
        renderNewForm();
      })
      .catch(handleFetchError);
  }

  // Client-side checks mirror launch.validate_new_dir_name as a courtesy
  // (one path segment of Latin letters, digits, dots, hyphens and
  // underscores, starting with a letter or digit, after trimming); the
  // server is the gate. tests/test_miniapp_create_folder.py fails if the
  // two drift.
  var FOLDER_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._-]*$/;
  var FOLDER_NAME_MAX = 64;
  // What Python's str.strip() removes (str.isspace), which differs from
  // JavaScript's trim(): Python strips \x1c-\x1f and \x85 and keeps \ufeff.
  var PY_SPACE = "\t\n\x0b\x0c\r\x1c-\x1f \x85\xa0\u1680\u2000-\u200a\u2028\u2029" +
    "\u202f\u205f\u3000";
  var PY_STRIP_RE = new RegExp("^[" + PY_SPACE + "]+|[" + PY_SPACE + "]+$", "g");

  function folderNameTrim(value) { return (value || "").replace(PY_STRIP_RE, ""); }

  // The reason a typed folder name would be refused, or "" (an empty name
  // has no reason: the button just waits for one).
  function folderNameError(value) {
    var trimmed = folderNameTrim(value);
    if (!trimmed) { return ""; }
    // Code points, as Python's len().
    if (Array.from(trimmed).length > FOLDER_NAME_MAX) {
      return t("ui.new.folder_too_long", { max: FOLDER_NAME_MAX });
    }
    if (!FOLDER_NAME_RE.test(trimmed)) { return t("ui.new.folder_pattern"); }
    return "";
  }

  // One request at a time: the button, Enter and a quick second tap all
  // come here, and nothing goes out while one is running. Every answer,
  // including a body that is not JSON and no answer at all, ends the busy
  // state, keeps the typed name and says why.
  function createFolder() {
    var nameEl = document.getElementById("new-folder-name");
    var folder = folderNameTrim(nameEl.value);
    // The button's gate.
    if (newState.folderBusy || !folder || !newState.cwd || folderNameError(folder) ||
        !(newOptions && newOptions.can_create)) {
      return;
    }
    newState.folderError = "";
    newState.folderBusy = true;
    refreshNewForm();
    fetch("/api/directories", {
      method: "POST",
      headers: authHeaders(true),
      body: JSON.stringify({ parent: newState.cwd, name: folder })
    }).then(function (res) {
      return res.json().then(function (data) { return data; }, function () { return null; })
        .then(function (data) { return { status: res.status, data: data }; });
    }).then(function (r) {
      newState.folderBusy = false;
      if (r.status !== 200 || !r.data || !r.data.path) {
        newState.folderError =
          (r.status === 403 && t("ui.new.folder_forbidden")) ||
          (r.status === 429 && t("ui.new.folder_too_many")) ||
          plain((r.data && r.data.detail) || "") ||
          t("ui.new.folder_failed");
        refreshNewForm();
        return;
      }
      // The server has just sanctioned this path inside an allowed root, so
      // Create will accept it; adding it locally shows it selected.
      var path = r.data.path;
      if (!newOptions) { newOptions = {}; }
      if (!newOptions.directories) { newOptions.directories = []; }
      if (newOptions.directories.indexOf(path) === -1) {
        newOptions.directories.push(path);
      }
      newState.cwd = path;
      newState.folderOpen = false;
      newState.folderError = "";
      // Only the sent name.
      if (folderNameTrim(nameEl.value) === folder) { nameEl.value = ""; }
      showNotice(t(r.data.existed ? "ui.new.folder_existed" : "ui.new.folder_created"), "ok");
      renderNewForm();
    }).catch(function () {
      newState.folderBusy = false;
      newState.folderError = t("ui.new.folder_unreachable");
      refreshNewForm();
    });
  }

  function submitNewSession() {
    var nameEl = document.getElementById("new-name");
    var errEl = document.getElementById("new-name-error");
    var create = document.getElementById("new-create");
    var name = nameEl.value.trim();
    if (!name) { return; }
    errEl.hidden = true;
    create.disabled = true;
    submitting = true;
    syncMainButton();

    fetch("/api/sessions", {
      method: "POST",
      headers: authHeaders(true),
      body: JSON.stringify({
        name: name,
        model: chosenModel(),
        cwd: newState.cwd,
        mode: newState.mode,
        effort: newState.effort
      })
    }).then(function (res) {
      return res.json().then(function (data) { return { status: res.status, data: data }; });
    }).then(function (r) {
      if (r.status === 200) {
        nameEl.value = "";
        if (tg && tg.HapticFeedback) {
          try { tg.HapticFeedback.notificationOccurred("success"); } catch (e) { /* old client */ }
        }
        // Say so in words, not just a haptic (nothing on a device with
        // haptics off). The toast is fixed, so it survives the navigation.
        showNotice(t("ui.new.created"), "ok");
        // Chosen settings become per-session overrides via the existing route.
        var label = r.data.label;
        // Await the overrides first: the session page loads settings once, so
        // racing them would show scope defaults for what was just chosen.
        var writes = Object.keys(newState.prefs).map(function (field) {
          return fetch("/api/sessions/" + encodeURIComponent(label) +
                "/preferences/" + encodeURIComponent(field), {
            method: "PUT",
            headers: authHeaders(true),
            body: JSON.stringify({ value: newState.prefs[field] })
          }).catch(function () { /* session exists; page will show truth */ });
        });
        newState.prefs = {};
        Promise.all(writes).then(function () {
          submitting = false;
          openDetail(label);
        });
        return;
      }
      // A name collision or rejected directory is answered beside its field.
      errEl.textContent = plain((r.data && r.data.detail) || "") ||
        t(r.status === 403 ? "ui.new.create_forbidden" : "ui.new.create_failed");
      errEl.hidden = false;
      submitting = false;
      create.disabled = false;
      syncMainButton();
    }).catch(function () {
      errEl.textContent = t("ui.new.create_unreachable");
      errEl.hidden = false;
      submitting = false;
      create.disabled = false;
      syncMainButton();
    });
  }

  // Typing runs the targeted refresh only, never renderNewForm.
  document.getElementById("new-name").addEventListener("input", refreshNewForm);
  document.getElementById("new-model-name").addEventListener("input", refreshNewForm);
  document.getElementById("new-folder-name").addEventListener("input", function () {
    newState.folderError = "";       // typing IS the retry
    refreshNewForm();
  });
  document.getElementById("new-folder-name").addEventListener("keydown", function (e) {
    // Enter is the commit for a one-field reveal; the button is for thumbs.
    if (e && (e.key === "Enter" || e.keyCode === 13)) {
      if (e.preventDefault) { e.preventDefault(); }
      createFolder();
    }
  });
  document.getElementById("new-folder-create").addEventListener("click", createFolder);
  document.getElementById("new-create").addEventListener("click", submitNewSession);
  document.getElementById("new-advanced-toggle").addEventListener("click", function () {
    var adv = document.getElementById("new-advanced");
    var btn = document.getElementById("new-advanced-toggle");
    adv.hidden = !adv.hidden;
    btn.setAttribute("aria-expanded", adv.hidden ? "false" : "true");
    btn.classList.toggle("is-open", !adv.hidden);
  });
  document.getElementById("new-session-btn").addEventListener("click", openNewSession);
  document.getElementById("detail-quick").addEventListener("click", function () {
    var key = this.getAttribute("data-action");
    if (key && currentView.label) { runDetailAction(currentView.label, key); }
  });
  document.getElementById("detail-activity").addEventListener("click", function () {
    if (!timelineOpen) { toggleTimeline(); }
    var tl = document.getElementById("tab-timeline");
    if (tl.scrollIntoView) {
      try { tl.scrollIntoView({ behavior: "smooth", block: "start" }); } catch (e) { /* old webview */ }
    }
  });
  document.getElementById("detail-answer").addEventListener("click", function () {
    if (currentView.label) { answerPrompt(currentView.label); }
  });
  document.getElementById("empty-new").addEventListener("click", openNewSession);

  // ---- artifacts ------------------------------------------------------
  // Claude's claude.ai pages, on their own tab. The owner sees every one;
  // anyone else only what the owner shared with them (the tab stays
  // hidden when that is nothing). Every request goes through artFetch,
  // never apiFetch: a refusal here must not end the app.
  var ART_LIST_EVERY_MS = 30000;
  var ART_SLOW_MS = 15000;
  var ART_LINK_KEY = "aipagerOpenLink";
  var ART_LEAVING_KEY = "aipagerLeaving";
  var ART_OWN_PAGE_KEY = "aipagerOwnPage";
  // When the app moves a site to another of its pages, the old frame is
  // removed first and the new one made only this much later: the old
  // page's last message (it has no sender once the page is gone) arrives
  // while there is no frame and is dropped, so the new frame keeps the
  // strict rule (any leaving closes it) from its very first moment.
  var ART_SWAP_MS = 250;
  var art = { data: null, sig: "", loadedAt: 0, loading: 0, seq: 0, slug: "",
              title: "", url: "", frame: null, slowTimer: null, site: false,
              ticket: "", pages: [] };

  // No timer of its own: the server always answers (its helper gives up
  // after a minute), the page's "taking longer" line offers Try again, and
  // a list read stuck for two minutes is simply asked again.
  function artFetch(path, method, body) {
    var headers = authHeaders();
    var opts = { method: method || "GET", headers: headers };
    if (body) {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    return fetch(path, opts).then(function (res) {
      return res.json().then(null, function () { return {}; }).then(function (data) {
        return { status: res.status, data: data || {} };
      });
    });
  }

  // The list, at most every 30 s while Sessions or Artifacts is on screen; the
  // first time (and after a change) read fresh from claude.ai.
  function artLoad(force) {
    // After the chat list: every request names the chosen chat.
    if (!chatList) { return; }
    if (art.loading && Date.now() - art.loading < 120000) { return; }
    if (!force && art.loadedAt && Date.now() - art.loadedAt < ART_LIST_EVERY_MS) { return; }
    var fresh = force || !art.data;
    art.loading = Date.now();
    artFetch("/api/artifacts" + (fresh ? "?fresh=1" : "")).then(function (r) {
      art.loading = 0;
      art.loadedAt = Date.now();
      if (r.status === 200) { art.data = r.data; }
      else if (!art.data || art.data.retrying) { art.data = ART_UNANSWERED; }   // never stuck on "loading"
      renderArtifacts();
      // Still being read: ask again soon instead of in 30 s.
      if (r.status === 200 && r.data && r.data.state === "loading") {
        art.loadedAt = Date.now() - ART_LIST_EVERY_MS + ART_LOADING_POLL_MS;
      }
    }, function () {
      art.loading = 0;
      art.loadedAt = Date.now();
      if (!art.data || art.data.retrying) { art.data = ART_UNANSWERED; renderArtifacts(); }
    });
  }

  // The list was never answered (the server or the network failed): the
  // tab says so and offers Try again, instead of loading for ever.
  var ART_UNANSWERED = { state: "failed", owner: false, unanswered: true, items: [] };

  var ART_SHOWN = { ok: true, unavailable: true, failed: true, loading: true };
  var ART_LOADING_POLL_MS = 2000;

  function renderArtifacts() {
    var wrap = document.getElementById("art-wrap");
    // The tab is always there (like Usage): before the first answer it
    // says the list is loading, and someone with nothing shared (the
    // server's "hidden", or any state the page does not know) is told so,
    // with no list.
    var d = art.data || { state: "loading", owner: false, items: [] };
    var known = !!ART_SHOWN[d.state];
    var items = known ? (d.items || []) : [];
    var sig = JSON.stringify([d.state, d.owner, d.can_share, items, L.code,
                              Math.floor(Date.now() / 60000)]);
    if (sig === art.sig) { return; }
    art.sig = sig;
    document.getElementById("art-share-btn").hidden = !(known && d.can_share);
    var msg = "";
    if (!known) { msg = t("ui.artifacts.none_shared"); }
    else if (d.state === "loading") { msg = t("ui.artifacts.list_loading"); }
    else if (d.state === "unavailable") { msg = t(artReasonKey(d.reason)); }
    else if (d.state === "failed") { msg = t("ui.artifacts.failed"); }
    else if (!items.length) { msg = t("ui.artifacts.empty"); }
    var note = document.getElementById("art-note");
    note.hidden = !msg;
    setText(note, msg);
    note.classList.toggle("is-loading", d.state === "loading");
    document.getElementById("art-list-retry").hidden =
      !((d.owner || d.unanswered) && (d.state === "unavailable" || d.state === "failed"));
    var list = document.getElementById("art-list");
    list.hidden = !items.length;
    artGrid(items, d.owner);
  }

  // ---- the cards, drawn virtually ---------------------------------------
  // Only the rows of cards near the screen are drawn: the list is as tall
  // as all of them, and each drawn row sits at its own place. Every card is
  // as tall as the tallest a card can be in this language and width (a
  // two-line title, the longest lines under it), measured on a hidden
  // card, so no card is cut and rows never move. The grid's columns follow
  // its width as the CSS grid did (at least ART_CARD_MIN wide).
  var ART_CARD_MIN = 128;
  var ART_GAP = 12;
  var ART_OVERSCAN = 3;
  var artV = { items: [], owner: false, cols: 1, rowH: 0, width: 0, drawn: Object.create(null),
               frame: 0, keptKey: "", keptH: 0, known: Object.create(null) };

  function artColumns(width) {
    return Math.max(1, Math.floor((width + ART_GAP) / (ART_CARD_MIN + ART_GAP)));
  }

  // The most hidden cards measured at once (one per kind of card; more
  // kinds than this: the rest is caught after drawing, artGrow).
  var ART_PROBES_MAX = 400;

  // The card height for the items: a hidden card for each different set
  // of lines under a title (its share count, where it opens, its age as
  // shown), each with a title over two lines, all measured in one go; the
  // tallest. A line that still wraps further is caught after drawing.
  function artCardHeight(list, colW, owner, known) {
    var long = new Array(41).join("W ");
    var now = Date.now() / 1000;
    var keys = Object.create(null);
    var probes = [];
    artV.items.forEach(function (it) {
      var age = typeof it.updated === "number" ? formatAge(Math.max(0, now - it.updated)) : "";
      var key = [owner && it.shared ? it.shared : 0, it.outside ? 1 : 0, age].join("|");
      if (keys[key]) { return; }
      keys[key] = true;
      // Measured already at this width (the minute's redraw measures only
      // kinds of card it has not seen).
      if (known[key] !== undefined || probes.length >= ART_PROBES_MAX) { return; }
      probes.push({ key: key, item: { slug: "probe", title: long, kind: it.kind,
                                      updated: it.updated, shared: it.shared,
                                      outside: it.outside } });
    });
    var cells = probes.map(function (probe) {
      var cell = artRow(probe.item, owner);
      cell.style.position = "absolute";
      cell.style.visibility = "hidden";
      cell.style.width = colW + "px";
      cell.setAttribute("aria-hidden", "true");
      list.appendChild(cell);
      return cell;
    });
    cells.forEach(function (cell, i) { known[probes[i].key] = cell.offsetHeight || 0; });
    cells.forEach(function (cell) { list.removeChild(cell); });
    var tallest = 0;
    Object.keys(keys).forEach(function (k) {
      if (known[k] !== undefined) { tallest = Math.max(tallest, known[k]); }
    });
    return Math.ceil(tallest);
  }

  // A new card height (and column count): the list's height follows, and
  // the card at the top of the screen stays where it was (the rows above
  // it changed height, so the page would move under a finger).
  function artSetLayout(cols, rowH) {
    var list = document.getElementById("art-list");
    var oldCols = artV.cols, oldH = artV.rowH;
    // Read before the list's height changes (a shorter list pulls the page
    // up by itself), then go to the place itself, not by an amount.
    var top = oldH > 0 ? list.getBoundingClientRect().top : 0;
    var y0 = window.pageYOffset || 0;
    artV.cols = cols;
    artV.rowH = rowH;
    var rows = Math.ceil(artV.items.length / cols);
    list.style.height = (rows * (rowH + ART_GAP) - ART_GAP) + "px";
    if (oldH > 0 && top < 0 && (oldH !== rowH || oldCols !== cols)) {
      var firstRow = Math.floor(-top / (oldH + ART_GAP));
      var into = -top - firstRow * (oldH + ART_GAP);
      // In a row: as far into it (at most its height); in the gap under
      // it: as far into the gap.
      var newInto = into <= oldH ? Math.min(into, rowH) : rowH + (into - oldH);
      var newRow = Math.floor(firstRow * oldCols / cols);
      var move = newRow * (rowH + ART_GAP) + newInto - (-top);
      if (move && typeof window.scrollTo === "function") { window.scrollTo(0, y0 + move); }
    }
  }

  // Columns, card height and the list's height for its width now. False
  // while the list cannot be measured (its tab is not on screen). While
  // the width, language and viewer stay the same, the card height never
  // shrinks (a list read every minute must not move the cards).
  function artLayout(force) {
    var list = document.getElementById("art-list");
    var width = list.clientWidth || 0;
    if (!width || !artV.items.length) { return false; }
    if (!force && width === artV.width && artV.rowH > 0) { return true; }
    artV.width = width;
    var cols = artColumns(width);
    var colW = (width - ART_GAP * (cols - 1)) / cols;
    var key = [width, L.code, artV.owner].join("|");
    if (artV.keptKey !== key) { artV.known = Object.create(null); }
    var h = Math.max(1, artCardHeight(list, colW, artV.owner, artV.known));
    if (artV.keptKey === key) { h = Math.max(h, artV.keptH); }
    artV.keptKey = key;
    artV.keptH = h;
    artClearRows();
    artSetLayout(cols, h);
    return true;
  }

  function artClearRows() {
    var list = document.getElementById("art-list");
    Object.keys(artV.drawn).forEach(function (k) {
      if (artV.drawn[k].parentNode === list) { list.removeChild(artV.drawn[k]); }
    });
    artV.drawn = Object.create(null);
  }

  // One row of cards, at its place.
  function artRowOf(r) {
    var row = make("div", "art-vrow");
    row.style.top = (r * (artV.rowH + ART_GAP)) + "px";
    row.style.height = artV.rowH + "px";
    row.style.gridTemplateColumns = "repeat(" + artV.cols + ", minmax(0, 1fr))";
    var n = artV.items.length;
    for (var i = r * artV.cols; i < Math.min(n, (r + 1) * artV.cols); i++) {
      var cell = artRow(artV.items[i], artV.owner);
      cell.setAttribute("role", "listitem");
      cell.setAttribute("aria-setsize", String(n));
      cell.setAttribute("aria-posinset", String(i + 1));
      row.appendChild(cell);
    }
    return row;
  }

  // Draw the rows near the screen, drop the others.
  function artDraw() {
    artV.frame = 0;
    if (currentView.type !== "artifacts" || !artLayout(false)) { return; }
    var list = document.getElementById("art-list");
    var top = list.getBoundingClientRect().top;
    var rows = Math.ceil(artV.items.length / artV.cols);
    var span = vRange(rows, artV.rowH + ART_GAP, -top, window.innerHeight || 0, ART_OVERSCAN);
    var keep = Object.create(null);
    var fresh = [];
    for (var r = span[0]; r < span[1]; r++) {
      keep[r] = true;
      if (!artV.drawn[r]) {
        artV.drawn[r] = artRowOf(r);
        list.appendChild(artV.drawn[r]);
        fresh.push(artV.drawn[r]);
      }
    }
    Object.keys(artV.drawn).forEach(function (k) {
      if (!keep[k]) { list.removeChild(artV.drawn[k]); delete artV.drawn[k]; }
    });
    artGrow(fresh);
  }

  // A newly drawn card taller than the row (a line that wraps further than
  // the measured one): every row grows to it and is drawn again. Rows only
  // grow, so this settles; only new rows are read (no layout per scroll).
  function artGrow(fresh) {
    var need = 0;
    fresh.forEach(function (row) {
      var cards = row.querySelectorAll ? row.querySelectorAll(".art-card") : [];
      for (var i = 0; i < cards.length; i++) {
        var c = cards[i];
        // Its content, and its own border.
        var border = (c.offsetHeight || 0) - (c.clientHeight || 0);
        need = Math.max(need, (c.scrollHeight || 0) + Math.max(0, border));
      }
    });
    if (need <= artV.rowH + 1) { return; }
    artV.keptH = Math.ceil(need);
    artClearRows();
    artSetLayout(artV.cols, artV.keptH);
    artDraw();
  }

  function artDrawSoon() {
    if (artV.frame) { return; }
    if (typeof window.requestAnimationFrame === "function") {
      artV.frame = window.requestAnimationFrame(artDraw);
    } else { artDraw(); }
  }

  // New items (a list read, a language, a poll): measured again and drawn.
  function artGrid(items, owner) {
    var list = document.getElementById("art-list");
    list.setAttribute("role", "list");
    artClearRows();
    artV.items = items;
    artV.owner = !!owner;
    artV.width = 0;               // measured again (the old layout kept for its place)
    if (!items.length) { list.style.height = ""; artV.rowH = 0; return; }
    artDraw();
  }

  // Why artifacts cannot be fetched, for the owner (the helper's reason).
  function artReasonKey(reason) {
    if (reason === "no_login") { return "ui.artifacts.unavailable"; }
    if (reason === "unsupported") { return "ui.artifacts.too_old"; }
    if (reason === "not_found" || reason === "needs_auth" || reason === "failed") {
      return "ui.artifacts.no_connector";
    }
    return "ui.artifacts.unreachable";
  }

  // What a card shows for each kind the server names (its icon); an
  // unknown kind is drawn as a page.
  var ART_KIND_ICONS = { page: "web", deck: "deck", doc: "page", sheet: "sheet",
                         design: "design", typed: "spark" };

  // One card, as claude.ai's gallery shows them: a preview panel for the
  // artifact's kind (claude.ai gives no picture of the page), then the
  // title and when it changed.
  function artRow(it, owner) {
    var card = make("button", "art-card");
    card.type = "button";
    var kind = Object.prototype.hasOwnProperty.call(ART_KIND_ICONS, it.kind) ? it.kind : "page";
    // The panel is a picture: what it says (the kind, opens on claude.ai)
    // is in the card's text too, so screen readers skip it.
    var thumb = make("span", "art-thumb art-k-" + kind);
    thumb.setAttribute("aria-hidden", "true");
    thumb.innerHTML = icon(ART_KIND_ICONS[kind], "art-kind");
    // Made from a claude.ai type (a Doc, a Sheet): it opens only there.
    // The badge says so at a glance; a tap shows its page in the app with
    // Open on claude.ai (the browser opens only on that second tap).
    if (it.outside) {
      var badge = make("span", "art-out");
      badge.innerHTML = icon("open");
      thumb.appendChild(badge);
    }
    var text = make("span", "art-text");
    var label = make("span", "art-name");
    label.setAttribute("dir", "auto");      // someone's title, any script
    label.textContent = plain(it.title);
    text.appendChild(label);
    if (owner && it.shared) {
      var meta = make("span", "art-meta");
      meta.textContent = tn("ui.artifacts.shared_with", it.shared);
      text.appendChild(meta);
    }
    if (it.outside) {
      var where = make("span", "art-meta art-where");
      where.textContent = t("ui.artifacts.opens_outside");
      text.appendChild(where);
    }
    if (typeof it.updated === "number") {
      var age = make("span", "art-meta");
      age.textContent = formatAge(Math.max(0, Date.now() / 1000 - it.updated));
      text.appendChild(age);
    }
    card.appendChild(thumb);
    card.appendChild(text);
    card.addEventListener("click", function () { openArtifact(it.slug, it.title); });
    // The owner's own artifact has a ⋯ over the preview's corner: Give
    // access, Open on claude.ai, Delete. A sibling of the card (a button
    // never holds another).
    var cell = make("div", "art-cell");
    cell.appendChild(card);
    if (artOwnerActs(it, owner)) {
      var more = make("button", "art-more");
      more.type = "button";
      more.setAttribute("aria-haspopup", "dialog");
      more.setAttribute("aria-label", t("ui.artifacts.actions_for", { title: plain(it.title) }));
      more.innerHTML = icon("dots");
      more.addEventListener("click", function () { openArtActions(it.slug, more, false); });
      cell.appendChild(more);
      cell.classList.add("has-more");
    }
    return cell;
  }

  // ---- the owner's actions on one artifact (the server checks every one) --

  // The artifact page's ⋯: the owner's own only.
  function artSyncPageMore(slug) {
    document.getElementById("art-more").hidden =
      !artOwnerActs(artItem(slug), !!(art.data && art.data.owner));
  }

  // Only the owner, and only on their own artifacts (not one someone
  // shared with them).
  function artOwnerActs(it, owner) {
    return owner === true && !!it && it.mine === true;
  }

  // The list's row for *slug*, or null.
  function artItem(slug) {
    var items = (art.data && art.data.items) || [];
    for (var i = 0; i < items.length; i++) {
      if (items[i].slug === slug) { return items[i]; }
    }
    return null;
  }

  function artActRow(name, label, hint, danger, onTap) {
    var row = make("button", "sheet-choice art-act" + (danger ? " is-danger" : ""));
    row.type = "button";
    row.innerHTML = icon(name);
    var text = make("span", "art-act-text");
    var head = make("span", "sheet-name");
    head.textContent = label;
    text.appendChild(head);
    if (hint) {
      var sub = make("span", "sheet-hint");
      sub.textContent = hint;
      text.appendChild(sub);
    }
    row.appendChild(text);
    row.addEventListener("click", onTap);
    return row;
  }

  // The ⋯ sheet. *onPage*: opened on the artifact's own page, which has
  // its Open on claude.ai button already.
  function openArtActions(slug, from, onPage) {
    var it = artItem(slug);
    if (!artOwnerActs(it, !!(art.data && art.data.owner))) { return; }
    var box = make("div", "sheet-body");
    var list = make("div", "sheet-list");
    if (it.shareable) {
      list.appendChild(artActRow("people", t("ui.artifacts.give_access"),
        it.shared ? tn("ui.artifacts.shared_with", it.shared) : t("ui.artifacts.only_you"),
        false, function () { closeOverlay(); openAccess(slug); }));
    }
    var link = typeof it.link === "string" && /^https:\/\/claude\.ai\//.test(it.link) ? it.link : "";
    if (!onPage && link) {
      list.appendChild(artActRow("open", t("ui.artifacts.open_site"), "", false,
        function () { closeOverlay(); openExternal(link); }));
    }
    list.appendChild(artActRow("delete", t("ui.artifacts.delete"), "", true,
      function () { askDeleteArtifact(slug, from); }));
    box.appendChild(list);
    openConfirm({ sheet: true, noOk: true, returnFocus: from, title: plain(it.title), node: box });
  }

  // What a refused delete says, by the server's error.
  var ART_DELETE_ERRORS = {
    unsupported: "ui.artifacts.delete_too_old", refused: "ui.artifacts.delete_refused",
    not_found: "ui.artifacts.gone", private_only: "ui.artifacts.private_only",
    expired: "ui.artifacts.delete_expired", busy: "ui.artifacts.delete_busy"
  };

  // Delete: Claude Code's own permission check asks about it (the tool
  // needs a person for each call), and its question is shown here, in
  // red, when it comes ("Asking Claude Code..." until then). A no (Cancel,
  // Back, the backdrop) goes back to Claude Code; while the delete runs,
  // nothing dismisses the dialog.
  function askDeleteArtifact(slug, from) {
    var it = artItem(slug);
    if (!artOwnerActs(it, !!(art.data && art.data.owner))) { closeOverlay(); return; }
    var focus = from && from.isConnected !== false ? from : null;
    var flow = { id: "", busy: false };
    function say(allow) {
      return artFetch("/api/artifacts/delete/answer", "POST", { id: flow.id, allow: allow });
    }
    function failed() {
      showNotice(t("ui.artifacts.delete_failed"), "err");
      // Whether it went is unknown, so the list is read again.
      art.loadedAt = 0;
      artLoad(true);
    }
    // A delete's end: gone, or why not.
    function settle(r, title) {
      if (r.status === 200 && r.data && r.data.ok === true) { artDeleted(slug, title); return; }
      if (r.status === 401) { handleFetchError({ authFailed: true }); return; }
      var err = r.data && r.data.error;
      var key = Object.prototype.hasOwnProperty.call(ART_DELETE_ERRORS, err)
        ? ART_DELETE_ERRORS[err] : "ui.artifacts.delete_failed";
      showNotice(t(key), "err");
      art.loadedAt = 0;
      artLoad(true);
    }
    function question(ask) {
      var title = plain(typeof ask.title === "string" ? ask.title : it.title);
      var run = function () {
        if (flow.busy) { return; }
        flow.busy = true;
        var ok = document.getElementById("confirm-ok");
        var cancel = document.getElementById("confirm-cancel");
        ok.disabled = true;
        cancel.disabled = true;
        ok.textContent = t("ui.artifacts.deleting");
        say(true).then(function (r) {
          flow.busy = false;
          if (confirmRun === run) { closeOverlay(); }
          settle(r, title);
        }, function () {
          flow.busy = false;
          if (confirmRun === run) { closeOverlay(); }
          failed();
        });
      };
      openConfirm({
        title: t("ui.artifacts.delete_title", { title: title }),
        body: t("ui.artifacts.delete_body"),
        confirmLabel: t("ui.artifacts.delete"),
        returnFocus: focus,
        stays: true,
        onCancel: function () {
          if (flow.busy) { return; }
          closeOverlay();
          say(false);
        },
        onConfirm: run
      });
    }
    var asking = function () { closeOverlay(); };
    openConfirm({ title: t("ui.artifacts.delete_checking"), body: "", noOk: true,
                  returnFocus: focus, onCancel: asking });
    artFetch("/api/artifacts/delete", "POST", { slug: slug }).then(function (r) {
      var shown = confirmCancel === asking;
      var ask = r.status === 200 && r.data ? r.data.ask : null;
      if (ask && typeof ask.id === "string") {
        flow.id = ask.id;
        // Cancelled (or the dialog went) while Claude Code was asked.
        if (!shown) { say(false); return; }
        question(ask);
        return;
      }
      if (shown) { closeOverlay(); }
      if (!shown && !(r.status === 200 && r.data && r.data.ok === true)) {
        // Cancelled, and it did not go: nothing to say.
        art.loadedAt = 0;
        artLoad(true);
        return;
      }
      // (A delete Claude Code did not ask about went even so: say so.)
      settle(r, plain(it.title));
    }, function () {
      if (confirmCancel === asking) { closeOverlay(); }
      failed();
    });
  }

  // Gone: off the list at once, its page or access page closed, and the
  // list read again.
  function artDeleted(slug, title) {
    var d = art.data;
    if (d && d.items) {
      d.items = d.items.filter(function (i) { return i.slug !== slug; });
      d.can_share = !!d.owner && d.items.some(function (i) { return i.shareable; });
    }
    art.sig = "";
    if ((currentView.type === "artifact" && art.slug === slug) ||
        (currentView.type === "access" && acc.slug === slug)) {
      showGrid();
    } else {
      renderArtifacts();
    }
    showNotice(t("ui.artifacts.deleted", { title: title }), "ok");
    haptic("notify", "success");
    art.loadedAt = 0;
  }

  // ---- Give access: who can see one artifact, a switch per person --------
  var acc = { slug: "", data: null, seq: 0, busy: false };

  function accessStatus(text, err) {
    var el = document.getElementById("access-status");
    el.textContent = text || "";
    el.className = "rp-status" + (err ? " is-err" : "");
    el.hidden = !text;
    if (text && err) { haptic("notify", "error"); }
  }

  function openAccess(slug) {
    var it = artItem(slug);
    if (!artOwnerActs(it, !!(art.data && art.data.owner)) || !it.shareable) { return; }
    acc.slug = slug;
    acc.data = null;
    acc.busy = false;
    acc.seq += 1;
    var seq = acc.seq;
    setText(document.getElementById("access-what"), plain(it.title));
    document.getElementById("access-wait").hidden = false;
    document.getElementById("access-body").hidden = true;
    accessStatus("");
    showView("access");
    artFetch("/api/artifacts/shares").then(function (r) {
      if (seq !== acc.seq) { return; }
      if (r.status === 200) { acc.data = r.data; renderAccess(); return; }
      if (r.status === 401) { handleFetchError({ authFailed: true }); }
      accessFailed(r.data && r.data.error === "private_only"
        ? "ui.artifacts.private_only" : "ui.share.failed");
    }, function () {
      if (seq !== acc.seq) { return; }
      accessFailed("ui.share.failed");
    });
  }

  // The page could not be read: say why, and nothing else (not "nobody to
  // share with", which it does not know).
  function accessFailed(key) {
    acc.data = null;
    document.getElementById("access-wait").hidden = true;
    document.getElementById("access-body").hidden = false;
    document.getElementById("access-nobody").hidden = true;
    var host = document.getElementById("access-list");
    host.innerHTML = "";
    host.hidden = true;
    accessStatus(t(key), true);
  }

  // Whether *person* sees the artifact now, by the server's last answer.
  function accessOn(personId) {
    var mine = ((acc.data && acc.data.shares) || {})[personId] || [];
    return mine.indexOf(acc.slug) >= 0;
  }

  function renderAccess() {
    var d = acc.data || {};
    var people = d.people || [];
    // Still one the owner can share (not deleted meanwhile).
    var listed = (d.artifacts || []).some(function (a) { return a.slug === acc.slug; });
    document.getElementById("access-wait").hidden = true;
    document.getElementById("access-body").hidden = false;
    document.getElementById("access-nobody").hidden = people.length > 0 || !listed;
    var host = document.getElementById("access-list");
    host.innerHTML = "";
    host.hidden = !people.length || !listed;
    if (!listed) {
      // Gone from the list (deleted), or the list cannot be read now.
      accessStatus(t(d.state === "ok" ? "ui.artifacts.gone" : "ui.artifacts.failed"), true);
      return;
    }
    people.forEach(function (p) {
      var row = make("label", "pick access-row");
      var text = make("span", "pick-text");
      var name = make("span", "shelf-label");
      name.setAttribute("dir", "auto");
      name.textContent = plain(personName(p));
      text.appendChild(name);
      if (p.chats && p.chats.length) {
        var meta = make("span", "shelf-meta");
        meta.setAttribute("dir", "auto");
        meta.textContent = plain(joinList(p.chats));
        text.appendChild(meta);
      }
      var sw = document.createElement("input");
      sw.type = "checkbox";
      sw.className = "access-switch";
      sw.setAttribute("role", "switch");
      sw.setAttribute("data-person", String(p.id));
      var on = accessOn(p.id);
      sw.checked = on;
      sw.setAttribute("aria-checked", on ? "true" : "false");
      sw.disabled = acc.busy;
      sw.addEventListener("change", function () { accessFlip(p, sw); });
      row.appendChild(text);
      row.appendChild(sw);
      host.appendChild(row);
    });
  }

  // A flip applies at once: the switch moves now, the others wait for the
  // answer (one change at a time, so answers cannot cross), and a failure
  // puts it back as the server last said.
  function accessFlip(p, sw) {
    if (acc.busy) { sw.checked = accessOn(p.id); return; }
    var on = sw.checked;
    acc.busy = true;
    sw.setAttribute("aria-checked", on ? "true" : "false");
    var all = document.querySelectorAll ? document.querySelectorAll("#access-list .access-switch") : [];
    for (var i = 0; i < all.length; i++) { all[i].disabled = true; }
    accessStatus("");
    var seq = acc.seq;
    var body = on ? { add: { people: [String(p.id)], slugs: [acc.slug] } }
                  : { remove: { person: String(p.id), slugs: [acc.slug] } };
    artFetch("/api/artifacts/shares", "POST", body).then(function (r) {
      acc.busy = false;
      if (seq !== acc.seq) { return; }
      if (r.status === 200 && r.data && r.data.shares) {
        var next = r.data;
        if (next.state !== "ok" && acc.data) {
          // A removal answers from the kept list, which may be unreadable
          // now: the artifacts are still the ones this page knew.
          next = { state: acc.data.state, artifacts: acc.data.artifacts,
                   people: next.people || acc.data.people, shares: next.shares };
        }
        acc.data = next;
        renderAccess();
        haptic("select");
        artSharedCount(acc.slug, r.data);
        return;
      }
      if (r.status === 401) { handleFetchError({ authFailed: true }); }
      renderAccess();
      accessStatus(t(r.data && r.data.error === "private_only"
        ? "ui.artifacts.private_only" : "ui.share.failed"), true);
    }, function () {
      acc.busy = false;
      if (seq !== acc.seq) { return; }
      renderAccess();
      accessStatus(t("ui.share.failed"), true);
    });
  }

  // The card's "Shared with N people" follows a change made here.
  function artSharedCount(slug, body) {
    var valid = {};
    (body.people || []).forEach(function (p) { valid[String(p.id)] = true; });
    var n = 0;
    Object.keys(body.shares || {}).forEach(function (pid) {
      if (valid[pid] && (body.shares[pid] || []).indexOf(slug) >= 0) { n += 1; }
    });
    var it = artItem(slug);
    if (it) { it.shared = n; art.sig = ""; }
    art.loadedAt = 0;
  }

  // The page: "sit tight" at once, the frame when the ticket is there.
  function artWait(mode, text, retry) {
    if (art.slowTimer) { clearTimeout(art.slowTimer); art.slowTimer = null; }
    var w = document.getElementById("art-wait");
    w.hidden = mode === "none";
    w.classList.toggle("is-error", mode === "error");
    document.getElementById("art-loading-text").hidden = mode !== "loading";
    document.getElementById("art-slow").hidden = true;
    var err = document.getElementById("art-error");
    err.hidden = mode !== "error";
    setText(err, mode === "error" ? text : "");
    document.getElementById("art-retry").hidden = !(mode === "error" && retry);
  }

  function artClearFrame() {
    art.seq += 1;
    if (art.slowTimer) { clearTimeout(art.slowTimer); art.slowTimer = null; }
    if (art.frame && art.frame.parentNode) { art.frame.parentNode.removeChild(art.frame); }
    art.frame = null;
  }

  function openArtifact(slug, title) {
    artClearFrame();
    var seq = art.seq;
    art.slug = slug;
    art.title = title || "";
    art.url = "";
    art.ticket = "";
    art.pages = [];
    setText(document.getElementById("art-title"), plain(art.title));
    artSyncPageMore(slug);
    document.getElementById("art-site").hidden = true;
    document.getElementById("art-partial").hidden = true;
    artWait("loading");
    showView("artifact");
    art.slowTimer = setTimeout(function () {
      if (seq !== art.seq) { return; }
      document.getElementById("art-slow").hidden = false;
      document.getElementById("art-retry").hidden = false;
    }, ART_SLOW_MS);
    artFetch("/api/artifacts/open", "POST", { slug: slug }).then(function (r) {
      if (seq !== art.seq) { return; }
      var d = r.data || {};
      art.url = typeof d.url === "string" ? d.url : "";
      document.getElementById("art-site").hidden = !/^https:/i.test(art.url);
      if (r.status === 200 && d.ticket) {
        if (d.title) { setText(document.getElementById("art-title"), plain(d.title)); }
        document.getElementById("art-partial").hidden = !d.partial;
        art.ticket = d.ticket;
        art.pages = Array.isArray(d.pages) ? d.pages.filter(function (p) {
          return typeof p === "string";
        }) : [];
        artShowFrame(d.ticket, seq, typeof d.entry === "string" ? d.entry : "");
        return;
      }
      if (r.status === 409 && d.error === "opens_outside") {
        // Made from a type (the list was older): the Open on claude.ai
        // button above takes it there.
        artWait("error", t("ui.artifacts.opens_outside_note"), false);
        art.loadedAt = 0;
        return;
      }
      var owner = !!(art.data && art.data.owner);
      var key = r.status === 404 ? "ui.artifacts.gone"
        : r.status === 413 ? "ui.artifacts.too_big"
        : (r.status === 503 && owner) ? artReasonKey(d.reason) : "ui.artifacts.open_failed";
      artWait("error", t(key), r.status !== 404 && r.status !== 413);
      if (r.status === 404) { art.loadedAt = 0; }     // the list is read again
    }, function () {
      if (seq === art.seq) { artWait("error", t("ui.artifacts.open_failed"), true); }
    });
  }

  // The frame's address: a page's ticket, or for an artifact of several
  // files its first page under the ticket (its files load beside it).
  function artFrameSrc(ticket, entry) {
    var base = "/artifact-view/" + encodeURIComponent(ticket);
    if (!entry || !/^[A-Za-z0-9_][A-Za-z0-9._@+-]*(\/[A-Za-z0-9_][A-Za-z0-9._@+-]*)*$/.test(entry)) {
      return base;
    }
    return base + "/" + entry.split("/").map(encodeURIComponent).join("/");
  }

  function artShowFrame(ticket, seq, entry) {
    var f = document.createElement("iframe");
    f.className = "art-frame";
    // Its own opaque origin: no sign-in, storage, page or API of the app.
    f.setAttribute("sandbox", "allow-scripts");
    f.setAttribute("referrerpolicy", "no-referrer");
    f.setAttribute("title", document.getElementById("art-title").textContent);
    // The first load is the page; a second means it navigated its own
    // frame to another address: it is closed, never shown in the app.
    // (A site's other pages are opened by the app in a new frame:
    // artOpenOwnPage.)
    var loads = 0;
    art.site = !!entry;
    f.addEventListener("load", function () {
      if (seq !== art.seq) { return; }
      loads += 1;
      if (loads === 1) { artWait("none"); return; }
      artClearFrame();
      artWait("error", t("ui.artifacts.navigated"), false);
    });
    f.src = artFrameSrc(ticket, entry);
    art.frame = f;
    document.getElementById("art-stage").appendChild(f);
  }

  // A site's page asks for another of its own pages: only one the site's
  // list has, opened by the app in a new frame (the page itself never
  // moves its frame; when it does, the frame is closed).
  function artOpenOwnPage(path) {
    if (!art.site || !art.ticket || typeof path !== "string"
        || art.pages.indexOf(path) < 0) { return; }
    var ticket = art.ticket;
    if (overlayCloser) { overlayCloser(); }   // a link question of the old page goes with it
    artClearFrame();
    artWait("loading");
    var seq = art.seq;
    setTimeout(function () {
      if (seq === art.seq) { artShowFrame(ticket, seq, path); }
    }, ART_SWAP_MS);
  }

  // A link tapped in the page: only https, only from our own frame, opened
  // by Telegram in the same handler (it allows that only right after a tap).
  function artLinkOk(url) {
    return typeof url === "string" && url.length <= 2048 && /^https:/i.test(url);
  }

  function openExternal(url) {
    if (!artLinkOk(url)) { return; }
    if (tg && typeof tg.openLink === "function") {
      try { tg.openLink(url); return; } catch (e) { /* older client */ }
    }
    try { window.open(url, "_blank", "noopener"); } catch (e2) { /* blocked */ }
  }

  // A link tapped in the page asks to be opened: the app shows the address
  // and opens it only on the person's own tap (never straight from the
  // page's message, which the page could send at any time).
  function onFrameMessage(e) {
    if (!art.frame) { return; }
    var data = e.data;
    var own = e.source === art.frame.contentWindow;
    // The page is unloading (it is loading another address in its frame):
    // the frame goes before anything else shows in it. Chromium delivers
    // this last message with no source when the page leaves from a script
    // in its head, so a sourceless one counts too: the most any message
    // can do here is close the frame.
    if ((own || e.source === null) && data && typeof data === "object"
        && data[ART_LEAVING_KEY]) {
      // A link question the page raised goes with it.
      if (overlayCloser) { overlayCloser(); }
      artClearFrame();
      artWait("error", t("ui.artifacts.navigated"), false);
      return;
    }
    if (!own) { return; }
    if (data && typeof data === "object" && ART_OWN_PAGE_KEY in data) {
      artOpenOwnPage(data[ART_OWN_PAGE_KEY]);
      return;
    }
    var url = data && typeof data === "object" ? data[ART_LINK_KEY] : null;
    if (!artLinkOk(url) || overlayCloser) { return; }
    openConfirm({
      title: t("ui.artifacts.link_title"), body: url,
      confirmLabel: t("ui.artifacts.link_open"), okClass: "",
      onConfirm: function () { openExternal(url); }
    });
  }
  if (typeof window.addEventListener === "function") {
    window.addEventListener("message", onFrameMessage);
  }

  document.getElementById("art-site").addEventListener("click", function () {
    openExternal(art.url);
  });
  document.getElementById("art-retry").addEventListener("click", function () {
    openArtifact(art.slug, art.title);
  });
  // The cards follow the page's scroll and width, and are measured again
  // when a font arrives (a late font changes how lines wrap).
  function artOnScroll() {
    if (currentView.type === "artifacts") { artDrawSoon(); }
  }
  function artOnFonts() {
    artV.keptKey = "";            // a font changes how lines wrap: measured anew
    artV.width = 0;
    artOnScroll();
  }
  function artListen() {
    if (typeof window.addEventListener === "function") {
      window.addEventListener("scroll", artOnScroll, { passive: true });
      window.addEventListener("resize", artOnScroll);
    }
    if (document.fonts && typeof document.fonts.addEventListener === "function") {
      document.fonts.addEventListener("loadingdone", artOnFonts);
    }
  }
  artListen();
  document.getElementById("art-more").addEventListener("click", function () {
    openArtActions(art.slug, document.getElementById("art-more"), true);
  });

  // ---- sharing (the owner only; the server checks it on every call) ----
  var shr = { data: null, what: {}, who: {}, open: {}, seq: 0, busy: false };

  function shareStatus(text, err) {
    var el = document.getElementById("share-status");
    el.textContent = text || "";
    el.className = "rp-status" + (err ? " is-err" : "");
    el.hidden = !text;
    if (text) { haptic("notify", err ? "error" : "success"); }
  }

  function openShare() {
    pickState = Object.create(null);         // a new visit: no search
    shr.busy = false;
    shr.seq += 1;
    var seq = shr.seq;
    shr.what = {};
    shr.who = {};
    document.getElementById("share-wait").hidden = false;
    document.getElementById("share-body").hidden = true;
    shareStatus("");
    showView("share");
    artFetch("/api/artifacts/shares").then(function (r) {
      if (seq !== shr.seq) { return; }
      shr.data = r.status === 200 ? r.data : { people: [], artifacts: [], shares: {} };
      renderShare();
      if (r.status !== 200) { shareStatus(t("ui.share.failed"), true); }
    }, function () {
      if (seq !== shr.seq) { return; }
      shr.data = { people: [], artifacts: [], shares: {} };
      renderShare();
      shareStatus(t("ui.share.failed"), true);
    });
  }

  // A label that is a username reads as @name; a display name as it is.
  function personName(p) {
    if (!p.label) { return String(p.id); }
    return /\s/.test(p.label) ? p.label : "@" + p.label;
  }

  function renderShare() {
    var d = shr.data || {};
    var people = d.people || [];
    document.getElementById("share-wait").hidden = true;
    document.getElementById("share-body").hidden = false;
    pickList(document.getElementById("share-what"), (d.artifacts || []).map(function (a) {
      return { id: a.slug, title: a.title, dir: "auto" };
    }), shr.what);
    pickList(document.getElementById("share-who"), people.map(function (p) {
      return { id: p.id, title: personName(p), sub: joinList(p.chats || []), dir: "ltr" };
    }), shr.who);
    document.getElementById("share-nobody").hidden = people.length > 0;
    shareSync();
    renderShareNow();
  }

  function pickRow(title, sub, dir) {
    var el = make("label", "pick");
    var box = document.createElement("input");
    box.type = "checkbox";
    var text = make("span", "pick-text");
    var label = make("span", "shelf-label");
    label.setAttribute("dir", dir || "auto");
    label.textContent = plain(title);
    text.appendChild(label);
    if (sub) {
      var meta = make("span", "shelf-meta");
      meta.setAttribute("dir", "auto");
      meta.textContent = plain(sub);
      text.appendChild(meta);
    }
    el.appendChild(box);
    el.appendChild(text);
    return { el: el, box: box };
  }

  // ---- virtual lists: only the rows in sight are drawn --------------------
  // The rows [first, last) to draw for a window [top, top + height) over
  // rows *stride* pixels apart, with *over* more rows on each side.
  function vRange(n, stride, top, height, over) {
    if (!(n > 0) || !(stride > 0) || !(height >= 0)) { return [0, 0]; }
    var first = Math.floor(top / stride) - over;
    var last = Math.ceil((top + height) / stride) + over;
    first = Math.max(0, Math.min(n, first));
    last = Math.max(first, Math.min(n, last));
    return [first, last];
  }

  // A picker's row height (one line of name, one of detail), the rows its
  // box shows before it scrolls, when it gets a search field, and the rows
  // drawn past each edge of a virtual list.
  var PICK_ROW_H = 52;
  var PICK_ROWS_SHOWN = 6;
  var PICK_SEARCH_AT = 7;
  var V_OVERSCAN = 4;
  // Each picker's search text, by its host's id (a new visit starts empty).
  var pickState = Object.create(null);

  // Text for matching: any script, case and width folded.
  function pickFold(text) {
    var s = String(text || "");
    if (typeof s.normalize === "function") { s = s.normalize("NFKC"); }
    return s.toLocaleLowerCase();
  }

  // The rows whose name (or detail: a person's chats) holds the search.
  function pickFilter(rows, query) {
    var q = pickFold(query).trim();
    if (!q) { return rows.slice(); }
    return rows.filter(function (r) {
      return pickFold(r.title).indexOf(q) >= 0 || pickFold(r.sub).indexOf(q) >= 0;
    });
  }

  // A checklist in a box of its own that scrolls (about six rows), drawn
  // virtually (only the rows in sight), with a search field when it is
  // long. "Select all" ticks every row the search shows; ticks live in
  // *chosen*, so they stay while rows scroll away or are filtered out, and
  // the count says how many are ticked in all.
  function pickList(host, rows, chosen) {
    var st = pickState[host.id] || (pickState[host.id] = { q: "" });
    host.innerHTML = "";
    host.hidden = rows.length === 0;
    if (!rows.length) { return; }
    var search = null;
    if (rows.length >= PICK_SEARCH_AT) {
      search = document.createElement("input");
      search.type = "search";
      search.className = "pick-search";
      search.setAttribute("placeholder", t("ui.share.search"));
      search.setAttribute("aria-label", t("ui.share.search"));
      search.value = st.q;
      host.appendChild(search);
    }
    var all = pickRow(t("ui.share.select_all"), "", "auto");
    all.el.classList.add("pick-all");
    host.appendChild(all.el);
    var box = make("div", "pick-box");
    box.setAttribute("role", "list");
    var spacer = make("div", "pick-spacer");
    box.appendChild(spacer);
    host.appendChild(box);
    var none = make("p", "pick-none");
    none.textContent = t("ui.share.no_match");
    host.appendChild(none);
    var count = make("p", "pick-count");
    count.setAttribute("aria-live", "polite");
    host.appendChild(count);
    var shown = [];
    var drawn = Object.create(null);
    var frame = 0;
    function sync() {
      var n = shown.filter(function (r) { return !!chosen[r.id]; }).length;
      all.box.checked = shown.length > 0 && n === shown.length;
      all.box.indeterminate = n > 0 && n < shown.length;
      all.box.disabled = shown.length === 0;
      var total = rows.filter(function (r) { return !!chosen[r.id]; }).length;
      count.hidden = total === 0;
      count.textContent = total ? tn("ui.share.selected", total) : "";
    }
    function row(i) {
      var r = shown[i];
      var p = pickRow(r.title, r.sub, r.dir);
      p.el.classList.add("pick-v");
      p.el.style.top = (i * PICK_ROW_H) + "px";
      p.el.setAttribute("role", "listitem");
      p.el.setAttribute("aria-setsize", String(shown.length));
      p.el.setAttribute("aria-posinset", String(i + 1));
      p.el.setAttribute("title", plain(r.title));
      p.box.checked = !!chosen[r.id];
      p.box.addEventListener("change", function () {
        if (p.box.checked) { chosen[r.id] = true; } else { delete chosen[r.id]; }
        sync();
        shareSync();
      });
      return p.el;
    }
    function draw() {
      frame = 0;
      var span = vRange(shown.length, PICK_ROW_H, box.scrollTop || 0,
                        Math.min(shown.length, PICK_ROWS_SHOWN) * PICK_ROW_H, V_OVERSCAN);
      var keep = Object.create(null);
      for (var i = span[0]; i < span[1]; i++) {
        keep[i] = true;
        if (!drawn[i]) {
          drawn[i] = row(i);
          box.appendChild(drawn[i]);
        }
      }
      Object.keys(drawn).forEach(function (k) {
        if (!keep[k]) { box.removeChild(drawn[k]); delete drawn[k]; }
      });
    }
    function redraw() {
      Object.keys(drawn).forEach(function (k) { box.removeChild(drawn[k]); });
      drawn = Object.create(null);
      draw();
    }
    function refilter() {
      shown = pickFilter(rows, st.q);
      spacer.style.height = (shown.length * PICK_ROW_H) + "px";
      box.style.height = (Math.min(shown.length, PICK_ROWS_SHOWN) * PICK_ROW_H) + "px";
      box.hidden = shown.length === 0;
      box.scrollTop = 0;
      none.hidden = shown.length > 0;
      redraw();
      sync();
    }
    box.addEventListener("scroll", function () {
      if (frame) { return; }
      if (typeof window.requestAnimationFrame === "function") {
        frame = window.requestAnimationFrame(draw);
      } else { draw(); }
    });
    all.box.addEventListener("change", function () {
      var on = all.box.checked;
      shown.forEach(function (r) {
        if (on) { chosen[r.id] = true; } else { delete chosen[r.id]; }
      });
      redraw();
      sync();
      shareSync();
    });
    if (search) {
      search.addEventListener("input", function () {
        st.q = search.value;
        refilter();
      });
    }
    refilter();
  }

  function shareSync() {
    var btn = document.getElementById("share-go");
    var d = shr.data || {};
    btn.disabled = shr.busy || !shareTicked(shr.what, d.artifacts, "slug").length ||
      !shareTicked(shr.who, d.people, "id").length;
  }

  function sharePost(body) {
    if (shr.busy) { return; }
    shr.busy = true;
    shareSync();
    var seq = shr.seq;
    artFetch("/api/artifacts/shares", "POST", body).then(function (r) {
      shr.busy = false;
      if (seq !== shr.seq) { return; }
      if (r.status === 200) {
        shr.data = r.data;
        if (body.add) { shr.what = {}; shr.who = {}; }
        renderShare();
        shareStatus(body.add ? t("ui.share.done") : "");
        art.loadedAt = 0;                       // the counts on the list change
        return;
      }
      shareSync();
      shareStatus(t("ui.share.failed"), true);
    }, function () {
      shr.busy = false;
      shareSync();
      shareStatus(t("ui.share.failed"), true);
    });
  }

  function renderShareNow() {
    var d = shr.data || {};
    var host = document.getElementById("share-now");
    host.innerHTML = "";
    var titles = Object.create(null);
    (d.artifacts || []).forEach(function (a) { titles[a.slug] = a.title; });
    var shown = 0;
    (d.people || []).forEach(function (p) {
      var slugs = ((d.shares || {})[p.id] || []).filter(function (s) { return s in titles; });
      if (!slugs.length) { return; }
      shown += 1;
      var box = make("div", "share-person");
      var head = make("button", "gone-toggle");
      var body = make("div", "share-items");
      var open = !!shr.open[p.id];
      setDisclosure(head, personName(p), open, tn("ui.share.count", slugs.length));
      body.hidden = !open;
      head.addEventListener("click", function () {
        shr.open[p.id] = !shr.open[p.id];
        renderShareNow();
      });
      slugs.forEach(function (slug) {
        var row = make("div", "share-item");
        var name = make("span", "share-item-title");
        name.setAttribute("dir", "auto");
        name.textContent = plain(titles[slug]);
        var stop = make("button", "share-stop");
        stop.textContent = t("ui.share.stop");
        stop.addEventListener("click", function () {
          sharePost({ remove: { person: p.id, slugs: [slug] } });
        });
        row.appendChild(name);
        row.appendChild(stop);
        body.appendChild(row);
      });
      var all = make("button", "share-stop share-stop-all");
      all.textContent = t("ui.share.stop_all");
      all.addEventListener("click", function () {
        sharePost({ remove: { person: p.id, all: true } });
      });
      body.appendChild(all);
      box.appendChild(head);
      box.appendChild(body);
      host.appendChild(box);
    });
    document.getElementById("share-now-wrap").hidden = shown === 0;
  }

  document.getElementById("art-list-retry").addEventListener("click", function () {
    // A placeholder until the answer: if Try again fails too, the tab
    // says so again (it is not a list to keep).
    art.data = { state: "loading", owner: !!(art.data && art.data.owner), items: [],
                 retrying: true };
    art.sig = "";
    renderArtifacts();
    artLoad(true);
  });
  document.getElementById("art-share-btn").addEventListener("click", openShare);
  // What Share sends: the ticks of rows still listed (a tick on one that
  // went meanwhile, after a removal, is not sent; the count says the same).
  function shareTicked(chosen, rows, key) {
    var listed = Object.create(null);
    (rows || []).forEach(function (r) { listed[String(r[key])] = true; });
    return Object.keys(chosen).filter(function (k) { return listed[k] === true; });
  }

  function shareGo() {
    var d = shr.data || {};
    var slugs = shareTicked(shr.what, d.artifacts, "slug");
    var people = shareTicked(shr.who, d.people, "id");
    if (!slugs.length || !people.length) { return; }
    sharePost({ add: { people: people, slugs: slugs } });
  }
  document.getElementById("share-go").addEventListener("click", shareGo);

  // ---- top-level tabs -------------------------------------------------

  var mainTab = "sessions";

  var MAIN_TABS = ["sessions", "artifacts", "usage", "settings"];

  function markMainTab(name) {
    mainTab = name;
    MAIN_TABS.forEach(function (n) {
      document.getElementById("maintab-" + n).classList.toggle("is-active", n === name);
    });
    // The bar scrolls sideways when the tabs do not fit: keep the chosen
    // one in sight (the bar only; the page itself never moves).
    var bar = document.getElementById("tabbar");
    var btn = document.getElementById("maintab-" + name);
    if (!bar || !btn || typeof btn.getBoundingClientRect !== "function") { return; }
    var b = bar.getBoundingClientRect();
    var r = btn.getBoundingClientRect();
    if (r.left < b.left) { bar.scrollLeft -= b.left - r.left; }
    else if (r.right > b.right) { bar.scrollLeft += r.right - b.right; }
  }

  function setMainTab(name) {
    markMainTab(name);
    tabScroll = Object.create(null);           // a new tab starts fresh
    // Switching tabs from inside a sub-page returns to the top level -
    // the back button is for going back, the tab bar is for switching.
    if (name === "usage") {
      openUsage();                              // fresh numbers on every open
    } else if (name === "settings") {
      showView("settings");
      updatesAutoWanted = true;                 // opening Settings checks for updates
      loadSettings();
    } else if (name === "artifacts") {
      openArtifactsTab();
    } else {
      showView("grid");
      pollTick();
    }
  }

  // The Artifacts tab: the list as last read, and a fresh read when it is
  // due (the sessions' poll reads it too, after the sessions).
  function openArtifactsTab() {
    showView("artifacts");
    renderArtifacts();
    artDraw();                                 // (measured once on screen)
    artLoad(false);
  }

  if (tg && tg.BackButton) {
    // Back closes an open layer before navigating: backing out of a
    // dialog must not drop the operator on the grid.
    tg.BackButton.onClick(function () {
      // Leaving mid-send would lose the outcome (the reference).
      if (currentView.type === "report" && rp.sending) {
        showNotice(t("ui.report.sending_wait"), "info");
        return;
      }
      // The layer on top closes first: a sheet or ⋮ opened over the name
      // field. Only with none open does Back cancel the rename (and stay
      // on the page).
      if (overlayCloser) { overlayCloser(); return; }
      if (renameEdit && currentView.type === "detail") { cancelRenameInline(); return; }
      showGrid();
    });
  }

  document.getElementById("detail-menu-btn").addEventListener("click", function () {
    if (overlayCloser) { closeOverlay(); return; }   // tapping ⋮ again closes
    openActionMenu();
  });
  // The backdrop dismisses; taps inside a layer stop propagation.
  document.getElementById("overlay").addEventListener("click", dismissOverlay);
  document.getElementById("action-menu").addEventListener("click", function (e) {
    if (e && e.stopPropagation) { e.stopPropagation(); }
  });
  document.getElementById("confirm-modal").addEventListener("click", function (e) {
    if (e && e.stopPropagation) { e.stopPropagation(); }
  });
  document.getElementById("confirm-cancel").addEventListener("click", dismissOverlay);
  document.getElementById("confirm-ok").addEventListener("click", onConfirmTap);
  // The session page: the pencil, its field, the model row.
  document.getElementById("detail-rename-btn").addEventListener("click", openRenameInline);
  document.getElementById("detail-rename-save").addEventListener("click", saveRenameInline);
  document.getElementById("detail-rename-cancel").addEventListener("click", function () {
    cancelRenameInline();
  });
  document.getElementById("detail-rename-input")
    .addEventListener("input", refreshRenameValidity);
  document.getElementById("detail-rename-input").addEventListener("keydown", function (e) {
    if (!e) { return; }
    // Enter saves (the same precedent as the new-folder-name field).
    if (e.key === "Enter" || e.keyCode === 13) {
      if (e.preventDefault) { e.preventDefault(); }
      saveRenameInline();
      return;
    }
    // Escape cancels the edit, and only the edit.
    if (e.key === "Escape") {
      if (e.stopPropagation) { e.stopPropagation(); }
      if (e.preventDefault) { e.preventDefault(); }
      cancelRenameInline();
    }
  });
  document.getElementById("detail-model-row").addEventListener("click", openModelSheet);
  document.addEventListener("keydown", function (e) {
    // The open layer's own close: the running-sessions dialog decides.
    if (overlayCloser && e && e.key === "Escape") { overlayCloser(); }
  });
  document.getElementById("maintab-sessions")
    .addEventListener("click", function () { setMainTab("sessions"); });
  document.getElementById("maintab-artifacts")
    .addEventListener("click", function () { setMainTab("artifacts"); });
  document.getElementById("maintab-usage")
    .addEventListener("click", function () { setMainTab("usage"); });
  document.getElementById("maintab-settings")
    .addEventListener("click", function () { setMainTab("settings"); });
  document.getElementById("updates-check")
    .addEventListener("click", function () { checkUpdates(false); });
  document.getElementById("gone-toggle").addEventListener("click", function () {
    goneCollapsed = !goneCollapsed;
    if (lastGridData) { renderGrid(lastGridData); }
  });
  document.getElementById("tab-timeline").addEventListener("click", toggleTimeline);
  document.getElementById("tab-diff").addEventListener("click", toggleDiff);
  document.getElementById("session-settings-reset").addEventListener("click", function () {
    // No undo, so it gets the destructive actions' confirmation.
    openConfirm({
      title: t("ui.confirm.reset"),
      body: t("ui.confirm.reset_body"),
      confirmLabel: t("ui.btn.reset"),
      onConfirm: resetSessionSettings
    });
  });

  // Ages tick on their own so "2m ago" does not sit stale between polls.
  setInterval(function () {
    if (document.visibilityState === "visible") { tickAges(); }
  }, 15000);

  // ---- chat switcher (roadmap 8.73) ----------------------------------
  // Shown only to someone in more than one chat; with one chat the page
  // looks exactly as before. Names only (the chat's label), never ids.
  var chatList = null;      // [{scope, label}] once /api/chats answered
  var chatsLoading = false;
  var chatEpoch = 0;        // bumped on a switch: answers for the old chat are dropped
  // Someone who picked a chat before: the first poll waits for /api/chats
  // so the default chat never flashes up first. Nobody else waits (a
  // one-chat install never stores a choice), so their first poll goes
  // out at once, as it always did.
  var waitForChats = !!readSavedScope() || !!readLang();

  function loadChats() {
    if (chatsLoading) { return; }
    chatsLoading = true;
    apiFetch("/api/chats").then(function (data) {
      chatsLoading = false;
      var list = data && Array.isArray(data.chats) ? data.chats : [];
      var current = data && typeof data.current === "string" ? data.current : "";
      var saved = readSavedScope();
      var pick = current;
      list.forEach(function (c) { if (c && c.scope === saved) { pick = saved; } });
      // A remembered chat they have left: forget it, so later loads stop
      // waiting for the chat list before their first poll.
      if (saved && pick !== saved) { saveScope(""); }
      var waited = waitForChats;
      chatList = list;
      chosenScope = pick;
      waitForChats = false;
      renderChatSwitcher();
      var go = function () {
        // A remembered chat that is not the server's default: anything
        // fetched before this answer was for the default chat.
        if (pick !== current) {
          resetChatState();
          refreshChatView();
        } else if (waited) {
          pollTick();
        }
      };
      // The viewer's language (multilingual phase 4): none for English, so
      // an English viewer's page goes on exactly as before (a language this
      // phone remembers is forgotten). A remembered language waits for its
      // catalog, so the grid never flashes English.
      var ui = data && data.ui;
      if (ui || L.code !== "en" || readLang()) {
        var switched = setUi(ui);
        if (waited) { switched.then(go, go); return; }
      }
      go();
    }).catch(function (err) {
      chatsLoading = false;
      handleFetchError(err);
    });
  }

  function chatSwitcherShown() {
    return !!(chatList && chatList.length > 1);
  }

  function renderChatSwitcher() {
    var host = document.getElementById("chat-switch");
    if (!chatSwitcherShown()) { host.hidden = true; return; }
    setAttr(host, "aria-label", t("ui.shell.chat_aria"));
    host.innerHTML = "";
    chatList.forEach(function (c) {
      var btn = make("button", "chat-chip" + (c.scope === chosenScope ? " is-active" : ""));
      btn.type = "button";
      btn.setAttribute("dir", "auto");   // a chat's name, in its own script
      btn.setAttribute("aria-pressed", c.scope === chosenScope ? "true" : "false");
      btn.textContent = plain(c.label);
      btn.addEventListener("click", function () { switchChat(c.scope); });
      host.appendChild(btn);
    });
    var spec = VIEWS[currentView.type];
    host.hidden = !(spec && spec.topLevel);
  }

  function switchChat(scope) {
    if (!scope || scope === chosenScope) { return; }
    chosenScope = scope;
    saveScope(scope);
    haptic("select");
    resetChatState();
    renderChatSwitcher();
    refreshChatView();
  }

  // Everything the page holds about the chat on screen.
  function resetChatState() {
    chatEpoch += 1;
    tabScroll = Object.create(null);           // the old chat's places
    // The running-sessions question was the old chat's.
    if (nsOffer) { closeOverlay(); }
    lastStatuses = Object.create(null);
    lastSessionsByLabel = Object.create(null);
    lastGridData = null;
    gridSig = null;
    tileMap = Object.create(null);
    beaconMap = Object.create(null);
    shelfMap = Object.create(null);
    document.getElementById("needs-you-list").innerHTML = "";
    document.getElementById("sessions-gone").innerHTML = "";
    document.getElementById("needs-you").hidden = true;
    document.getElementById("gone-wrap").hidden = true;
    document.getElementById("waiting-badge").hidden = true;
    lastDetailData = null;
    settingsData = null;
    newOptions = null;
    newState.cwd = "";
    newState.mode = "auto";
    newState.modePicked = false;
    hideUpdates();
    hideReport();
  }

  function refreshChatView() {
    closeOverlay();
    if (mainTab === "settings") {
      showView("settings");
      loadSettings();
    } else if (mainTab === "usage") {
      showGridSkeleton();   // the old chat's tiles go before Sessions is opened
      openUsage();          // the new chat's numbers, or its own line
    } else if (mainTab === "artifacts") {
      showGridSkeleton();
      openArtifactsTab();
    } else {
      showView("grid");
      showGridSkeleton();
      pollTick();
    }
  }

  // ---- the page's language: static text, switching, remembering --------

  // Static strings that hold a command (the command never translated).
  var STATIC_PARAMS = { "ui.empty.text": { command: "/new" } };

  // Every element the markup marks: its text, its aria-label, its
  // placeholder, or (data-i18n-num) a number in the page's digits.
  function applyStatic() {
    var nodes = document.querySelectorAll(
      "[data-i18n],[data-i18n-label],[data-i18n-placeholder],[data-i18n-num]");
    for (var i = 0; i < nodes.length; i++) {
      var node = nodes[i];
      var key = node.getAttribute("data-i18n-num");
      if (key) { setText(node, num(key)); }
      key = node.getAttribute("data-i18n");
      if (key) { setText(node, t(key, STATIC_PARAMS[key])); }
      key = node.getAttribute("data-i18n-label");
      if (key) { setAttr(node, "aria-label", t(key, STATIC_PARAMS[key])); }
      key = node.getAttribute("data-i18n-placeholder");
      if (key) { setAttr(node, "placeholder", t(key, STATIC_PARAMS[key])); }
    }
    // "Loading..." in the page's language until the grid writes the
    // version line (and its dir) there.
    setAttr(document.getElementById("daemon-line"), "dir", "auto");
    paintFolderBusy();
  }

  // The last language other than English, kept on this phone so a later
  // open waits for it instead of flashing English. Storage can be missing
  // or throw; then the page just starts in English.
  function readLang() {
    try { return window.localStorage.getItem(LANG_KEY) || ""; } catch (e) { return ""; }
  }
  function rememberLang(code) {
    try {
      if (code) {
        window.localStorage.setItem(LANG_KEY, code);
      } else if (readLang()) {
        window.localStorage.removeItem(LANG_KEY);
      }
    } catch (e) { /* no storage */ }
  }

  var langSeq = 0;           // the latest switch wins
  var langLoading = "";      // "code|version" whose catalog is on its way
  var langPromise = null;

  // ui: the server's {code, rtl, v}, or nothing for English. Resolves once
  // the page shows that language (or kept its own, when the catalog could
  // not be had: English is a complete fallback).
  function setUi(ui) {
    if (!ui || !ui.code || ui.code === "en") {
      langSeq += 1;
      langLoading = "";
      rememberLang("");
      if (L.code !== "en") {
        L = englishLang();
        applyLang();
      }
      return Promise.resolve();
    }
    var version = String(ui.v || "");
    if (ui.code === L.code && version === L.v) { return Promise.resolve(); }
    var want = ui.code + "|" + version;
    if (langLoading === want && langPromise) { return langPromise; }
    var seq = ++langSeq;
    langLoading = want;
    langPromise = apiFetch("/api/i18n/" + encodeURIComponent(ui.code) + ".json?v=" +
                           encodeURIComponent(version))
      .then(function (cat) {
        if (seq !== langSeq) { return; }
        langLoading = "";
        if (!cat || cat.code !== ui.code) { return; }
        L = langFrom(cat, version);
        rememberLang(cat.code);
        applyLang();
      }, function () {
        if (seq === langSeq) { langLoading = ""; }
      });
    return langPromise;
  }

  function applyLang() {
    paintLang();
    rerender();
  }

  // <html lang dir> and the marked strings in the page's language.
  function paintLang() {
    var root = document.documentElement;
    if (root && root.setAttribute) {
      root.setAttribute("lang", L.code);
      root.setAttribute("dir", L.rtl ? "rtl" : "ltr");
    }
    applyStatic();
  }

  // What is on screen, again in the page's language. Only Settings asks
  // the server again (its schema and words are the server's); everything
  // else redraws from what the page holds.
  function rerender() {
    if (overlayCloser) { closeOverlay(); }
    cancelRenameInline(true);
    if (connState) { setConnState(connState); }
    // The grid's nodes carry their words: build them again.
    gridSig = null;
    art.sig = "";
    renderArtifacts();
    tileMap = Object.create(null);
    beaconMap = Object.create(null);
    shelfMap = Object.create(null);
    if (!gridSkeleton) {
      document.getElementById("sessions").innerHTML = "";
      document.getElementById("grid-totals").setAttribute("data-key", "");
    }
    document.getElementById("needs-you-list").innerHTML = "";
    document.getElementById("sessions-gone").innerHTML = "";
    if (lastGridData) { renderGrid(lastGridData); }
    detailSig = Object.create(null);
    if (currentView.type === "detail" && lastDetailData) {
      renderDetailData(lastDetailData);
      if (diffOpen && lastDiffData) { renderDiff(lastDiffData); }
    }
    if (sessionSettingsData) { renderSessionSettings(); }
    if (currentView.type === "new") { renderNewForm(); }
    if (settingsData) { renderSettings(); }
    if (currentView.type === "settings") { loadSettings(); }
    renderUpdates();
    if (rp.report) { rpFacts(); rpErrors(); rpToggles(); rpOnInput(); }
    if (rp.result) {
      rpEl("rp-copy").textContent = t("ui.btn.copy");
      rpEl("rp-done").textContent = t(rp.result.retry ? "ui.btn.try_again" : "ui.btn.done");
    }
    rpSync();
    renderChatSwitcher();
    mainKey = "";
    syncMainButton();
  }

  // ---- polling loop -------------------------------------------------

  function pollTick() {
    if (authExpired) { return; }
    if (document.visibilityState !== "visible") { return; }
    if (!chatList) {
      loadChats();                 // asked again after a failed first try
      if (waitForChats) { return; }
    }
    // What a view polls is declared in VIEWS; polls:null (Settings, the
    // new form) polls nothing.
    var spec = VIEWS[currentView.type];
    var mode = spec ? spec.polls : null;
    if (mode === null || mode === undefined) { return; }
    if (mode === "detail" && !currentView.label) { return; }

    if (mode === "grid") {
      var epoch = chatEpoch;
      apiFetch("/api/sessions")
        .then(function (data) {
          if (epoch !== chatEpoch) { return; }   // for the chat left behind
          lastSuccessAt = Date.now();
          consecutiveFailures = 0;
          setConnState("live");
          renderGrid(data);
          // The artifacts list after the sessions: it never delays them.
          artLoad(false);
        })
        .catch(handleFetchError);
    } else {
      apiFetch("/api/sessions/" + encodeURIComponent(currentView.label))
        .then(function (data) {
          lastSuccessAt = Date.now();
          consecutiveFailures = 0;
          setConnState("live");
          renderDetailData(data);
        })
        .catch(function (err) {
          if (err && err.httpStatus === 404) {
            // Left the caller's scope: back to the grid, not a connectivity error.
            showGrid();
            return;
          }
          handleFetchError(err);
        });
    }
  }

  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible") { pollTick(); }
  });

  // The link's language: the markup is already in it; this keeps the
  // page's own state the same as after any switch, and this phone
  // remembers it too.
  if (L.code !== "en") {
    paintLang();
    rememberLang(L.code);
  }

  if (!initData) {
    document.getElementById("daemon-line").textContent = "";
    showFatal(t("ui.conn.no_init"));
    return;
  }

  showGridSkeleton();
  syncChrome();
  pollTick();
  pollTimer = setInterval(pollTick, POLL_INTERVAL_MS);
})();
"""

__all__ = ["APP_JS"]
