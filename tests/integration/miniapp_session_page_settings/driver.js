// Black-box driver for the Mini App session page (design: Mini App session
// page, edit in place). It serves the page GET / returns by request
// interception only (no socket, no network), stubs Telegram's WebApp
// script, opens a session by tapping its tile the way a person does, and
// then taps, types and presses keys in a real headless Chromium.
//   node driver.js <config.json>
// The config carries the page per language, the catalogs, and one entry
// per scenario: the session payload the fake server answers, the model
// choices, and canned answers for the write routes. The scenario's steps
// live below, keyed by name. Each scenario reports named observations
// (plain JSON values); the pytest side asserts on them one by one.
// Prints one JSON line: {results: {<scenario>: {...observations}}, errors}.
const fs = require("fs");
const path = require("path");
const CFG = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));

function loadPlaywright() {
  for (const t of [process.env.AIPAGER_PLAYWRIGHT_CORE, "playwright-core", "playwright"]) {
    if (!t) continue;
    try { return require(t); } catch (e) { /* next */ }
  }
  return null;
}

// Telegram's WebApp stand-in. BackButton's handler is kept so a scenario
// can press Back for real; its visibility is recorded too.
function stub() {
  return `(function(){
  window.__tg = {back: null, backShown: false, alerts: [], confirms: []};
  window.Telegram = {WebApp: {initData: "auth_date=1&user=%7B%22id%22%3A1%7D&hash=x",
  initDataUnsafe: {}, version: "8.0", platform: "android", colorScheme: "light",
  themeParams: {}, isExpanded: true, viewportHeight: 800, ready(){}, expand(){}, close(){},
  onEvent(){}, offEvent(){}, isVersionAtLeast(){ return true; }, setHeaderColor(){},
  setBackgroundColor(){}, enableVerticalSwipes(){}, disableVerticalSwipes(){},
  showConfirm(m, cb){ window.__tg.confirms.push(m); cb && cb(false); },
  showAlert(m, cb){ window.__tg.alerts.push(m); cb && cb(); },
  showPopup(p, cb){ window.__tg.confirms.push(p && p.message); cb && cb(null); },
  BackButton: {show(){ window.__tg.backShown = true; }, hide(){ window.__tg.backShown = false; },
    onClick(fn){ window.__tg.back = fn; }, offClick(){}},
  MainButton: {show(){}, hide(){}, setText(){}, onClick(){}, offClick(){}, setParams(){},
    showProgress(){}, hideProgress(){}},
  HapticFeedback: {impactOccurred(){}, notificationOccurred(){}, selectionChanged(){}}}};})();`;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---- page probes (run inside the page) --------------------------------

// Is an element shown: in the document, not under [hidden], laid out.
function shownJs(sel) {
  const el = document.querySelector(sel);
  if (!el || el.closest("[hidden]")) return false;
  const r = el.getBoundingClientRect();
  return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== "hidden";
}

async function shown(page, sel) { return page.evaluate(shownJs, sel); }
async function text(page, sel) {
  return page.evaluate((s) => {
    const el = document.querySelector(s);
    return el ? el.textContent.replace(/\s+/g, " ").trim() : null;
  }, sel);
}
async function attr(page, sel, name) {
  return page.evaluate(([s, n]) => {
    const el = document.querySelector(s);
    return el ? el.getAttribute(n) : null;
  }, [sel, name]);
}
async function disabled(page, sel) {
  return page.evaluate((s) => {
    const el = document.querySelector(s);
    return el ? !!el.disabled : null;
  }, sel);
}
async function focusedId(page) {
  return page.evaluate(() => {
    const a = document.activeElement;
    if (!a || a === document.body) return null;
    return a.id || (a.dataset && (a.dataset.mode || a.dataset.level || a.dataset.model)
      ? "[" + (a.dataset.mode ? "data-mode=" + a.dataset.mode : a.dataset.level
        ? "data-level=" + a.dataset.level : "data-model=" + a.dataset.model) + "]"
      : a.tagName.toLowerCase());
  });
}
// The shown ⋮ menu items as their act-<key> classes (and texts).
async function menuKeys(page) {
  return page.evaluate(() => {
    const menu = document.getElementById("action-menu");
    if (!menu || menu.closest("[hidden]")) return null;
    const out = [];
    for (const el of menu.querySelectorAll(".menu-item")) {
      if (el.closest("[hidden]")) continue;
      const m = [...el.classList].find((c) => c.startsWith("act-") || c.startsWith("mode-"));
      out.push(m ? m.replace(/^act-/, "") : "?" + el.textContent.trim());
    }
    return out;
  });
}
async function menuTexts(page) {
  return page.evaluate(() => {
    const menu = document.getElementById("action-menu");
    if (!menu) return [];
    return [...menu.querySelectorAll(".menu-item")].filter((e) => !e.closest("[hidden]"))
      .map((e) => e.textContent.replace(/\s+/g, " ").trim());
  });
}
async function overlayOpen(page) {
  return page.evaluate(() => {
    const o = document.getElementById("overlay");
    return !!o && !o.hidden && !o.closest("[hidden]");
  });
}
async function noticeText(page) {
  return page.evaluate(() => {
    const cands = [...document.querySelectorAll(".notice, #notice, .toast, [role=status]")];
    return cands.filter((e) => !e.closest("[hidden]")).map((e) => e.textContent.replace(/\s+/g, " ").trim())
      .filter(Boolean).join(" | ");
  });
}

// ---- one scenario ------------------------------------------------------

async function runScenario(browser, sc, out) {
  const L = CFG.langs[sc.lang || "en"];
  const ctx = await browser.newContext({ viewport: { width: 390, height: 900 },
    reducedMotion: sc.reduced_motion ? "reduce" : "no-preference" });
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  // The fake server: the session payload (mutable, so a scenario can make
  // the next poll answer something else), canned write answers, requests.
  const st = { detail: sc.detail, requests: [], held: [], hold: new Set() };
  const label = sc.detail.label;
  const base = "/api/sessions/" + encodeURIComponent(label);
  const grid = {
    daemon: { version: "1.8.2", bot_username: "alice_bot", uptime_seconds: 60 },
    totals: { total: 1, busy: 0, waiting: 0, idle: 1, gone: 0 },
    sessions: [sc.row], can_act: sc.detail.can_act !== false,
  };
  await page.route("**/*", async (route) => {
    const req = route.request();
    const u = new URL(req.url());
    if (u.host !== "miniapp.test") return route.abort();
    const p = u.pathname;
    const method = req.method();
    if (p === "/") return route.fulfill({ contentType: "text/html; charset=utf-8", body: L.page });
    if (p === "/telegram-web-app.js")
      return route.fulfill({ contentType: "application/javascript", body: stub() });
    if (p.startsWith("/fonts/")) return route.fulfill({ status: 404, body: "" });
    if (p.startsWith("/api/i18n/")) return route.fulfill({ json: L.catalog || {} });
    const ui = L.ui ? { ui: L.ui } : {};
    if (method !== "GET") {
      let body = null;
      try { body = JSON.parse(req.postData() || "null"); } catch (e) { body = req.postData(); }
      st.requests.push({ method, path: p, body });
    }
    if (p === "/api/sessions") return route.fulfill({ json: Object.assign({}, grid, ui) });
    if (p === "/api/chats") return route.fulfill({ json: Object.assign({ chats: [], current: "" }, ui) });
    if (p === "/api/session-options") return route.fulfill({ json: sc.options || { models: [] } });
    const now = "/api/sessions/" + encodeURIComponent(st.detail.label);
    if ((p === base || p === now) && method === "GET")
      return route.fulfill({ json: Object.assign({}, st.detail, ui) });
    if (p === base + "/preferences") return route.fulfill({ json: { schema: [], values: {}, can_edit: true } });
    const canned = (sc.responses || {})[p];
    if (method === "POST" && canned && canned.abort) return route.abort("failed");
    if (method === "POST" && canned) {
      const answer = () => route.fulfill({ status: canned.status || 200, json: canned.body || {} });
      if (st.hold.has(p)) { st.held.push(answer); return; }
      return answer();
    }
    return route.fulfill({ json: {} });
  });
  const posts = (suffix) => st.requests.filter((r) => r.method === "POST" && r.path === base + suffix);
  const writes = () => st.requests.filter((r) => r.method !== "GET");
  const releaseHeld = async () => { const h = st.held.splice(0); for (const f of h) await f(); };
  const T = { page, st, base, posts, writes, releaseHeld, label, sc };
  try {
    await page.goto("http://miniapp.test/", { waitUntil: "domcontentloaded" });
    await page.waitForSelector("#sessions .tile, #sessions-gone .shelf-row",
                               { state: "attached", timeout: 20000 });
    if (L.code !== "en")
      await page.waitForFunction((c) => document.documentElement.lang === c, L.code, { timeout: 20000 });
    // Tap the session's tile, as a person does (a finished one sits on
    // the Finished shelf: open it first).
    if (await page.$("#sessions-gone .shelf-row")) {
      await page.click("#gone-toggle");
      await page.waitForSelector("#sessions-gone .shelf-row", { timeout: 10000 });
      await page.click("#sessions-gone .shelf-row");
    } else {
      await page.evaluate((lbl) => {
        const tile = [...document.querySelectorAll("#sessions .tile")].find((t) =>
          (t.querySelector(".tile-label") || {}).textContent === lbl);
        tile.click();
      }, label);
    }
    await page.waitForSelector("#view-detail:not([hidden]) #detail-settings", { timeout: 20000 });
    await page.waitForFunction((lbl) => {
      const el = document.getElementById("detail-label");
      return el && el.textContent.trim() === lbl;
    }, label, { timeout: 20000 });
    if ((sc.options || {}).models && (sc.options.models.length) && sc.wait_model_row !== false
        && sc.detail.can_act !== false && !sc.detail.controls_reason
        && (sc.detail.model_switch || {}).available)
      await page.waitForSelector("#detail-model-row:not([disabled])", { timeout: 10000 });
    await sleep(150);
    await SCENARIOS[sc.steps](T, out);
  } catch (e) {
    out.__driver_error = String(e && e.stack || e).slice(0, 1500);
  } finally {
    out.__page_errors = errors;
    await ctx.close();
  }
}

// ---- helpers used by scenarios ---------------------------------------

async function openMenuKeys(T) {
  const kebab = await shown(T.page, "#detail-menu-btn");
  if (!kebab) return null;
  await T.page.click("#detail-menu-btn");
  await sleep(150);
  const keys = await menuKeys(T.page);
  const texts = await menuTexts(T.page);
  await T.page.keyboard.press("Escape");
  await sleep(150);
  return { keys, texts };
}

async function openEditor(T) {
  await T.page.click("#detail-rename-btn");
  await sleep(120);
}

// ---- scenarios -------------------------------------------------------

const SCENARIOS = {
  // Header and Info observations, plus the ⋮ menu, for any status.
  async look(T, o) {
    const p = T.page;
    o.label = await text(p, "#detail-label");
    o.rename_btn_shown = await shown(p, "#detail-rename-btn");
    o.rename_btn_disabled = await disabled(p, "#detail-rename-btn");
    o.rename_btn_aria = await attr(p, "#detail-rename-btn", "aria-label");
    o.rename_btn_title = await attr(p, "#detail-rename-btn", "title");
    o.effort_arias = await p.evaluate(() => [...document.querySelectorAll("#detail-effort button.effort-stop")]
      .map((b) => b.getAttribute("aria-label")));
    o.effort_roles = await p.evaluate(() => [...document.querySelectorAll("#detail-effort button.effort-stop")]
      .map((b) => b.getAttribute("role")));
    o.mode_roles = await p.evaluate(() => [...document.querySelectorAll("#detail-mode button.mode-seg-btn")]
      .map((b) => b.getAttribute("role")));
    o.mode_texts = await p.evaluate(() => [...document.querySelectorAll("#detail-mode button.mode-seg-btn")]
      .map((b) => b.textContent.trim()));
    o.settings_heading = await p.evaluate(() => {
      const h = document.querySelector("#detail-settings h2, #detail-settings h3, #detail-settings .sect-title");
      return h ? h.textContent.trim() : null;
    });
    o.info_heading = await p.evaluate(() => {
      const h = document.querySelector("#detail-info h2, #detail-info h3, #detail-info .sect-title");
      return h ? h.textContent.trim() : null;
    });
    o.order = await p.evaluate(() => {
      const ids = ["detail-settings", "detail-info"];
      const all = [...document.querySelectorAll("#view-detail *")];
      return ids.map((i) => all.indexOf(document.getElementById(i)));
    });
    o.section_order = await p.evaluate(() => {
      const ids = ["detail-preview", "detail-settings", "detail-info", "tab-diff",
                   "tab-timeline", "session-settings-title", "session-settings-groups"];
      const all = [...document.querySelectorAll("#view-detail *")];
      return ids.map((i) => all.indexOf(document.getElementById(i)));
    });
    await p.setViewportSize({ width: 320, height: 900 });
    await sleep(200);
    o.scroll_320 = await p.evaluate(() => [document.documentElement.scrollWidth, window.innerWidth]);
    await p.setViewportSize({ width: 390, height: 900 });
    await sleep(100);
    o.editor_shown = await shown(p, "#detail-rename");
    o.ring_text = await text(p, "#detail-ring");
    o.ring_class = await attr(p, "#detail-ring", "class");
    o.state_line = await text(p, "#detail-state");
    o.settings_shown = await shown(p, "#detail-settings");
    o.info_shown = await shown(p, "#detail-info");
    o.facts = await p.evaluate(() => [...document.querySelectorAll("#detail-facts > .fact")]
      .filter((e) => !e.closest("[hidden]")).map((e) => e.getAttribute("data-fact")));
    o.fact_labels = await p.evaluate(() => [...document.querySelectorAll("#detail-facts > .fact")]
      .filter((e) => !e.closest("[hidden]")).map((e) => (e.querySelector("dt") || e).textContent.trim()));
    o.context_meter = await p.evaluate(() => !!document.querySelector('#detail-facts > .fact[data-fact="context"] .ubar'));
    o.meter_elsewhere = await p.evaluate(() => [...document.querySelectorAll("#view-detail .ubar")]
      .filter((e) => !e.closest("#detail-facts") && !e.closest("[hidden]")).length);
    o.cwd_mono = await p.evaluate(() => {
      const dd = document.querySelector('#detail-facts > .fact[data-fact="cwd"] dd') ||
        document.querySelector('#detail-facts > .fact[data-fact="cwd"]');
      return dd ? getComputedStyle(dd).fontFamily : null;
    });
    // How many times a needle appears in the visible text of the page view.
    o.visible_text = await p.evaluate(() => document.getElementById("view-detail").innerText);
    o.model_value = await text(p, "#detail-model-value");
    o.model_row_disabled = await disabled(p, "#detail-model-row");
    o.model_row_state = await attr(p, "#detail-model-row", "data-state");
    o.model_row_haspopup = await attr(p, "#detail-model-row", "aria-haspopup");
    o.model_note = (await shown(p, "#detail-model-note")) ? await text(p, "#detail-model-note") : "";
    o.effort_role = await attr(p, "#detail-effort", "role");
    o.effort_state = await attr(p, "#detail-effort", "data-state");
    o.effort_levels = await p.evaluate(() => [...document.querySelectorAll("#detail-effort button.effort-stop")]
      .map((b) => b.getAttribute("data-level")));
    o.effort_checked = await p.evaluate(() => [...document.querySelectorAll("#detail-effort button.effort-stop")]
      .filter((b) => b.getAttribute("aria-checked") === "true").map((b) => b.getAttribute("data-level")));
    o.effort_disabled = await p.evaluate(() => [...document.querySelectorAll("#detail-effort button.effort-stop")]
      .filter((b) => b.disabled).map((b) => b.getAttribute("data-level")));
    o.effort_value = await text(p, "#detail-effort-value");
    o.effort_note = (await shown(p, "#detail-effort-note")) ? await text(p, "#detail-effort-note") : "";
    o.mode_role = await attr(p, "#detail-mode", "role");
    o.modes = await p.evaluate(() => [...document.querySelectorAll("#detail-mode button.mode-seg-btn")]
      .map((b) => b.getAttribute("data-mode")));
    o.mode_checked = await p.evaluate(() => [...document.querySelectorAll("#detail-mode button.mode-seg-btn")]
      .filter((b) => b.getAttribute("aria-checked") === "true").map((b) => b.getAttribute("data-mode")));
    o.mode_disabled = await p.evaluate(() => [...document.querySelectorAll("#detail-mode button.mode-seg-btn")]
      .filter((b) => b.disabled).map((b) => b.getAttribute("data-mode")));
    o.mode_describedby = await p.evaluate(() => [...document.querySelectorAll("#detail-mode button.mode-seg-btn")]
      .filter((b) => b.disabled).map((b) => b.getAttribute("aria-describedby")));
    o.mode_help = (await shown(p, "#detail-mode-help")) ? await text(p, "#detail-mode-help") : "";
    o.mode_help_warn = await p.evaluate(() => {
      const el = document.getElementById("detail-mode-help");
      return !!el && el.classList.contains("is-warn");
    });
    o.mode_note = (await shown(p, "#detail-mode-note")) ? await text(p, "#detail-mode-note") : "";
    o.readonly_note = (await shown(p, "#detail-settings-readonly")) ? await text(p, "#detail-settings-readonly") : "";
    o.settings_note = (await shown(p, "#detail-settings-note")) ? await text(p, "#detail-settings-note") : "";
    // Every enabled button inside the Settings card.
    o.settings_enabled_buttons = await p.evaluate(() => [...document.querySelectorAll("#detail-settings button")]
      .filter((b) => !b.disabled && !b.closest("[hidden]")).map((b) => b.id || b.getAttribute("data-level") ||
        b.getAttribute("data-mode") || b.className));
    // The model value's colour vs the page's accent and ink.
    o.model_value_color = await p.evaluate(() => {
      const el = document.getElementById("detail-model-value");
      return el ? getComputedStyle(el).color : null;
    });
    o.menu = await openMenuKeys(T);
    o.menu_enabled = await (async () => {
      if (!(await shown(p, "#detail-menu-btn"))) return [];
      await p.click("#detail-menu-btn");
      await sleep(150);
      const en = await p.evaluate(() => [...document.querySelectorAll("#action-menu .menu-item")]
        .filter((e) => !e.closest("[hidden]") && !e.disabled).map((e) => e.className));
      await p.keyboard.press("Escape");
      await sleep(150);
      return en;
    })();
  },

  // Tap every Settings control of a viewer who may not act: nothing is sent.
  async tap_everything(T, o) {
    const p = T.page;
    for (const sel of ["#detail-model-row", "#detail-effort button.effort-stop[data-level=low]",
      "#detail-effort button.effort-stop[data-level=max]", "#detail-mode button.mode-seg-btn[data-mode=auto]",
      "#detail-mode button.mode-seg-btn[data-mode=full]", "#detail-rename-btn"]) {
      await p.evaluate((s) => { const el = document.querySelector(s); if (el) el.click(); }, sel);
      await sleep(150);
      if (await overlayOpen(p)) {
        await p.evaluate(() => { const b = document.getElementById("confirm-ok"); if (b && !b.hidden) b.click(); });
        await sleep(150);
      }
    }
    o.overlay_after = await overlayOpen(p);
    o.editor_shown = await shown(p, "#detail-rename");
    o.writes = T.writes();
  },

  // ---- inline rename ----
  async rename_open(T, o) {
    const p = T.page;
    await openEditor(T);
    o.editor_shown = await shown(p, "#detail-rename");
    o.label_shown = await shown(p, "#detail-label");
    o.input_value = await p.inputValue("#detail-rename-input");
    o.focused = await focusedId(p);
    o.selection = await p.evaluate(() => {
      const i = document.getElementById("detail-rename-input");
      return [i.selectionStart, i.selectionEnd, i.value.length];
    });
    o.maxlength = await attr(p, "#detail-rename-input", "maxlength");
    o.input_aria = await attr(p, "#detail-rename-input", "aria-label");
    o.save_aria = await attr(p, "#detail-rename-save", "aria-label");
    o.cancel_aria = await attr(p, "#detail-rename-cancel", "aria-label");
    o.save_disabled_unchanged = await disabled(p, "#detail-rename-save");
  },
  async rename_escape(T, o) {
    const p = T.page;
    await openEditor(T);
    await p.fill("#detail-rename-input", "web-two");
    await p.press("#detail-rename-input", "Escape");
    await sleep(200);
    o.editor_shown = await shown(p, "#detail-rename");
    o.label = await text(p, "#detail-label");
    o.label_shown = await shown(p, "#detail-label");
    o.on_page = await shown(p, "#view-detail");
    o.writes = T.writes();
    o.focused = await focusedId(p);
  },
  async rename_cancel(T, o) {
    const p = T.page;
    await openEditor(T);
    await p.fill("#detail-rename-input", "web-two");
    await p.click("#detail-rename-cancel");
    await sleep(200);
    o.editor_shown = await shown(p, "#detail-rename");
    o.label = await text(p, "#detail-label");
    o.label_shown = await shown(p, "#detail-label");
    o.writes = T.writes();
    o.focused = await focusedId(p);
  },
  async rename_back(T, o) {
    const p = T.page;
    await openEditor(T);
    await p.fill("#detail-rename-input", "web-two");
    await p.evaluate(() => window.__tg.back && window.__tg.back());
    await sleep(250);
    o.editor_shown = await shown(p, "#detail-rename");
    o.label = await text(p, "#detail-label");
    o.on_page = await shown(p, "#view-detail");
    o.grid_shown = await shown(p, "#view-grid");
    o.writes = T.writes();
    // A second Back, with no editor open, leaves the page as before.
    await p.evaluate(() => window.__tg.back && window.__tg.back());
    await sleep(250);
    o.second_back_left = !(await shown(p, "#view-detail"));
  },
  // Reopen after a cancel: the field holds the name again, not the typed text.
  async rename_reopen(T, o) {
    const p = T.page;
    await openEditor(T);
    await p.fill("#detail-rename-input", "web-two");
    await p.click("#detail-rename-cancel");
    await sleep(150);
    await openEditor(T);
    o.input_value = await p.inputValue("#detail-rename-input");
  },
  async rename_enter(T, o) {
    const p = T.page;
    await openEditor(T);
    await p.fill("#detail-rename-input", "web-two");
    // The server knows the session by its new name once it answers.
    T.st.detail = Object.assign({}, T.st.detail, { label: "web-two" });
    await p.press("#detail-rename-input", "Enter");
    await sleep(900);
    o.posts = T.posts("/rename");
    o.label = await text(p, "#detail-label");
    o.editor_shown = await shown(p, "#detail-rename");
  },
  async rename_save_btn(T, o) {
    const p = T.page;
    await openEditor(T);
    await p.fill("#detail-rename-input", "web-two");
    o.save_disabled_valid = await disabled(p, "#detail-rename-save");
    // The server knows the session by its new name once it answers.
    T.st.detail = Object.assign({}, T.st.detail, { label: "web-two" });
    await p.click("#detail-rename-save");
    await sleep(900);
    o.posts = T.posts("/rename");
    o.label = await text(p, "#detail-label");
    o.editor_shown = await shown(p, "#detail-rename");
  },
  // While the POST is open, ✓ is disabled and a second Enter sends nothing more.
  async rename_inflight(T, o) {
    const p = T.page;
    T.st.hold.add(T.base + "/rename");
    await openEditor(T);
    await p.fill("#detail-rename-input", "web-two");
    await p.press("#detail-rename-input", "Enter");
    await sleep(200);
    o.save_disabled_inflight = await disabled(p, "#detail-rename-save");
    await p.press("#detail-rename-input", "Enter").catch(() => {});
    await p.evaluate(() => { const b = document.getElementById("detail-rename-save"); if (b) b.click(); });
    await sleep(200);
    o.posts_inflight = T.posts("/rename").length;
    await T.releaseHeld();
    await sleep(300);
  },
  // Each invalid name: ✓ disabled, a reason shown, Enter sends nothing.
  async rename_invalid(T, o) {
    const p = T.page;
    await openEditor(T);
    o.cases = {};
    for (const [key, value] of Object.entries(T.sc.invalid || {})) {
      await p.fill("#detail-rename-input", value);
      await sleep(80);
      const c = {};
      c.save_disabled = await disabled(p, "#detail-rename-save");
      c.error_shown = await shown(p, "#detail-rename-error");
      c.error = await text(p, "#detail-rename-error");
      const before = T.posts("/rename").length;
      await p.press("#detail-rename-input", "Enter");
      await sleep(150);
      c.sent = T.posts("/rename").length - before;
      c.editor_still_open = await shown(p, "#detail-rename");
      o.cases[key] = c;
    }
    // Typing past 64 characters: the field keeps 64 (maxlength).
    await p.fill("#detail-rename-input", "");
    await p.type("#detail-rename-input", "a".repeat(65));
    o.typed_65_length = (await p.inputValue("#detail-rename-input")).length;
    o.valid = {};
    for (const [key, value] of Object.entries(T.sc.valid || {})) {
      await p.fill("#detail-rename-input", value);
      await sleep(80);
      o.valid[key] = { save_disabled: await disabled(p, "#detail-rename-save"),
                       error_shown: await shown(p, "#detail-rename-error") };
    }
  },
  async rename_refused(T, o) {
    const p = T.page;
    await openEditor(T);
    await p.fill("#detail-rename-input", "web-two");
    await p.press("#detail-rename-input", "Enter");
    await sleep(500);
    o.posts = T.posts("/rename").length;
    o.editor_shown = await shown(p, "#detail-rename");
    o.input_value = await p.inputValue("#detail-rename-input");
    o.error_shown = await shown(p, "#detail-rename-error");
    o.error = await text(p, "#detail-rename-error");
    o.label = await text(p, "#detail-label");
    o.on_page = await shown(p, "#view-detail");
    // A poll while the field is open never clobbers what was typed.
    await p.fill("#detail-rename-input", "typed-by-me");
    await sleep(3000);
    o.input_after_poll = await p.inputValue("#detail-rename-input");
    o.editor_after_poll = await shown(p, "#detail-rename");
  },

  // ---- model sheet ----
  async model_sheet(T, o) {
    const p = T.page;
    await p.click("#detail-model-row");
    await sleep(250);
    o.overlay_sheet = await p.evaluate(() => document.getElementById("overlay").classList.contains("is-sheet"));
    o.modal_sheet = await p.evaluate(() => document.getElementById("confirm-modal").classList.contains("is-sheet"));
    o.title = await text(p, "#confirm-title");
    o.choices = await p.evaluate(() => [...document.querySelectorAll("#model-sheet-list button.sheet-choice")]
      .filter((b) => !b.closest("[hidden]")).map((b) => b.getAttribute("data-model")));
    o.warning = await p.evaluate(() => {
      const w = document.querySelector("#confirm-modal .callout-warning");
      if (!w || w.closest("[hidden]")) return null;
      return { role: w.getAttribute("role"),
               title: (w.querySelector(".callout-title") || {}).textContent || "",
               paras: [...w.querySelectorAll("p")].filter((x) => !x.classList.contains("callout-title"))
                 .map((x) => x.textContent.trim()) };
    });
    o.ok_shown = await shown(p, "#confirm-ok");
    o.cancel_text = await text(p, "#confirm-cancel");
    o.posts_on_open = T.posts("/model").length;
    // Pick the second choice (or the only one).
    T.st.hold.add(T.base + "/model");
    const pick = o.choices[1] || o.choices[0];
    o.picked = pick;
    await p.evaluate((m) => {
      const b = [...document.querySelectorAll("#model-sheet-list button.sheet-choice")]
        .find((x) => x.getAttribute("data-model") === m);
      b.click();
    }, pick);
    await sleep(250);
    o.overlay_after_pick = await overlayOpen(p);
    o.posts = T.posts("/model");
    o.value_while_sending = await text(p, "#detail-model-value");
    o.row_disabled_while_sending = await disabled(p, "#detail-model-row");
    await T.releaseHeld();
    await sleep(500);
    o.value_after = await text(p, "#detail-model-value");
    o.notice = await noticeText(p);
  },
  async model_sheet_close(T, o) {
    const p = T.page;
    const ways = {
      escape: async () => p.keyboard.press("Escape"),
      back: async () => p.evaluate(() => window.__tg.back && window.__tg.back()),
      cancel: async () => p.click("#confirm-cancel"),
      backdrop: async () => p.mouse.click(195, 20),
    };
    o.ways = {};
    for (const [name, fn] of Object.entries(ways)) {
      await p.click("#detail-model-row");
      await sleep(250);
      const opened = await overlayOpen(p);
      await fn();
      await sleep(250);
      o.ways[name] = { opened, closed: !(await overlayOpen(p)), focused: await focusedId(p),
                       on_page: await shown(p, "#view-detail") };
    }
    o.posts = T.posts("/model").length;
  },
  // A poll that changes what the open sheet offered closes it.
  async model_sheet_change(T, o) {
    const p = T.page;
    await p.click("#detail-model-row");
    await sleep(250);
    o.opened = await overlayOpen(p);
    T.st.detail = Object.assign({}, T.st.detail,
      { model_switch: { available: false, reason: "Session is busy." } });
    await sleep(3200);
    o.closed = !(await overlayOpen(p));
    o.posts = T.posts("/model").length;
  },
  async model_unconfirmed(T, o) {
    const p = T.page;
    await p.click("#detail-model-row");
    await sleep(250);
    await p.evaluate(() => document.querySelector("#model-sheet-list button.sheet-choice").click());
    await sleep(600);
    o.value = await text(p, "#detail-model-value");
    o.posts = T.posts("/model").length;
  },
  async model_refused(T, o) {
    const p = T.page;
    await p.click("#detail-model-row");
    await sleep(250);
    await p.evaluate(() => document.querySelector("#model-sheet-list button.sheet-choice").click());
    await sleep(600);
    o.posts = T.posts("/model").length;
    o.visible = await p.evaluate(() => document.body.innerText);
    o.on_page = await shown(p, "#view-detail");
    o.row_disabled = await disabled(p, "#detail-model-row");
  },

  // A poll that changes nothing keeps the open sheet open.
  async model_sheet_poll_same(T, o) {
    const p = T.page;
    await p.click("#detail-model-row");
    await sleep(250);
    o.opened = await overlayOpen(p);
    await sleep(3200);
    o.still_open = await overlayOpen(p);
  },
  // A poll that takes Full access away while its confirm is open closes it.
  async mode_confirm_change(T, o) {
    const p = T.page;
    await p.click("#detail-mode button.mode-seg-btn[data-mode=full]");
    await sleep(250);
    o.opened = await overlayOpen(p);
    T.st.detail = Object.assign({}, T.st.detail, { modes: T.sc.modes_after });
    await sleep(3200);
    o.closed = !(await overlayOpen(p));
    o.posts = T.posts("/perms").length;
    o.notice = await noticeText(p);
  },
  async rename_network(T, o) {
    const p = T.page;
    await openEditor(T);
    await p.fill("#detail-rename-input", "web-two");
    await p.press("#detail-rename-input", "Enter");
    await sleep(500);
    o.posts = T.posts("/rename").length;
    o.editor_shown = await shown(p, "#detail-rename");
    o.input_value = await p.inputValue("#detail-rename-input");
    o.visible = await p.evaluate(() => document.body.innerText);
    o.save_disabled_after = await disabled(p, "#detail-rename-save");
  },
  async effort_refused(T, o) {
    const p = T.page;
    await p.click("#detail-effort button.effort-stop[data-level=low]");
    await sleep(600);
    o.posts = T.posts("/effort").length;
    o.visible = await p.evaluate(() => document.body.innerText);
    o.disabled_after = await p.evaluate(() => [...document.querySelectorAll("#detail-effort button.effort-stop")]
      .filter((b) => b.disabled).length);
    o.checked_after = await p.evaluate(() => [...document.querySelectorAll("#detail-effort button.effort-stop")]
      .filter((b) => b.getAttribute("aria-checked") === "true").map((b) => b.getAttribute("data-level")));
  },

  // ---- effort ----
  async effort_pick(T, o) {
    const p = T.page;
    T.st.hold.add(T.base + "/effort");
    await p.click(`#detail-effort button.effort-stop[data-level=${T.sc.pick}]`);
    await sleep(200);
    o.posts = T.posts("/effort");
    o.disabled_while_sending = await p.evaluate(() => [...document.querySelectorAll("#detail-effort button.effort-stop")]
      .filter((b) => b.disabled).length);
    o.value_while_sending = await text(p, "#detail-effort-value");
    // A second tap while sending sends nothing more.
    await p.evaluate(() => { const b = document.querySelector("#detail-effort button.effort-stop[data-level=low]"); if (b) b.click(); });
    await sleep(150);
    o.posts_after_second_tap = T.posts("/effort").length;
    await T.releaseHeld();
    T.st.detail = Object.assign({}, T.st.detail, { effort: T.sc.pick });
    await sleep(600);
    o.disabled_after = await p.evaluate(() => [...document.querySelectorAll("#detail-effort button.effort-stop")]
      .filter((b) => b.disabled).length);
  },
  async effort_same(T, o) {
    const p = T.page;
    await p.click(`#detail-effort button.effort-stop[data-level=${T.sc.pick}]`);
    await sleep(150);
    await p.focus(`#detail-effort button.effort-stop[data-level=${T.sc.pick}]`);
    await p.keyboard.press("Enter");
    await sleep(300);
    o.posts = T.posts("/effort").length;
  },
  async effort_keys(T, o) {
    const p = T.page;
    await p.focus(`#detail-effort button.effort-stop[data-level=${T.sc.from}]`);
    await p.keyboard.press(T.sc.key);
    await sleep(150);
    o.focused = await focusedId(p);
    o.posts_after_arrow = T.posts("/effort").length;
    await p.keyboard.press("Enter");
    await sleep(300);
    o.posts = T.posts("/effort");
  },

  // ---- permissions ----
  async mode_tap(T, o) {
    const p = T.page;
    await p.click(`#detail-mode button.mode-seg-btn[data-mode=${T.sc.pick}]`, { force: true });
    await sleep(300);
    o.overlay_open = await overlayOpen(p);
    o.overlay_sheet = await p.evaluate(() => document.getElementById("overlay").classList.contains("is-sheet"));
    o.title = await text(p, "#confirm-title");
    o.body = await text(p, "#confirm-body");
    o.ok = await text(p, "#confirm-ok");
    o.cancel = await text(p, "#confirm-cancel");
    o.focused = await focusedId(p);
    o.posts_before_ok = T.posts("/perms").length;
    o.tg_confirms = await p.evaluate(() => window.__tg.confirms.length);
    if (o.overlay_open && T.sc.answer === "ok") {
      await p.click("#confirm-ok");
      await sleep(400);
    } else if (o.overlay_open && T.sc.answer === "cancel") {
      await p.click("#confirm-cancel");
      await sleep(300);
      o.focused_after_cancel = await focusedId(p);
    }
    o.posts = T.posts("/perms");
    o.overlay_after = await overlayOpen(p);
    o.notice = await noticeText(p);
    o.visible = await p.evaluate(() => document.body.innerText);
  },
  // While a mode POST is open the segments are disabled.
  async mode_inflight(T, o) {
    const p = T.page;
    T.st.hold.add(T.base + "/perms");
    await p.click(`#detail-mode button.mode-seg-btn[data-mode=${T.sc.pick}]`);
    await sleep(200);
    o.disabled_while_sending = await p.evaluate(() => [...document.querySelectorAll("#detail-mode button.mode-seg-btn")]
      .filter((b) => b.disabled).map((b) => b.getAttribute("data-mode")));
    await p.evaluate(() => { const b = document.querySelector("#detail-mode button.mode-seg-btn[data-mode=ask]"); if (b) b.click(); });
    await sleep(150);
    o.posts_inflight = T.posts("/perms").length;
    await T.releaseHeld();
    await sleep(300);
  },
  // ---- a layer opened over an inline rename (review iteration 1) ----
  // Open ✎, type, open the model sheet (or ⋮) on top, then press Back
  // (or Escape) three times, observing after each press.
  async rename_layer_back(T, o) {
    const p = T.page;
    const press = T.sc.press === "escape"
      ? async () => p.keyboard.press("Escape")
      : async () => p.evaluate(() => window.__tg.back && window.__tg.back());
    const layerOpen = async () => (T.sc.layer === "menu"
      ? (await menuKeys(p)) !== null : overlayOpen(p));
    await openEditor(T);
    await p.fill("#detail-rename-input", "web-two");
    await p.click(T.sc.layer === "menu" ? "#detail-menu-btn" : "#detail-model-row");
    await sleep(250);
    o.layer_opened = await layerOpen();
    o.steps = [];
    for (let i = 0; i < 3; i++) {
      await press();
      await sleep(300);
      const s = { layer_open: await layerOpen(),
                  editor_shown: await shown(p, "#detail-rename"),
                  on_page: await shown(p, "#view-detail"),
                  label: await text(p, "#detail-label") };
      s.input_value = s.editor_shown ? await p.inputValue("#detail-rename-input") : null;
      o.steps.push(s);
      if (!s.on_page) break;
    }
    o.writes = T.writes();
  },

  // ---- focus after a pick settles (review iteration 1) ----
  // A keyboard user focuses a control, presses Enter, the answer comes
  // back and the next poll reports the new value: where is the focus?
  async focus_after_pick(T, o) {
    const p = T.page;
    const kind = T.sc.kind;
    if (kind === "model") {
      T.st.hold.add(T.base + "/model");
      await p.focus("#detail-model-row");
      await p.keyboard.press("Enter");
      await sleep(250);
      o.sheet_opened = await overlayOpen(p);
      await p.focus('#model-sheet-list button.sheet-choice[data-model="' + T.sc.pick + '"]');
      await p.keyboard.press("Enter");
    } else if (kind === "effort") {
      T.st.hold.add(T.base + "/effort");
      await p.focus(`#detail-effort button.effort-stop[data-level=${T.sc.pick}]`);
      await p.keyboard.press("Enter");
    } else {
      T.st.hold.add(T.base + "/perms");
      await p.focus(`#detail-mode button.mode-seg-btn[data-mode=${T.sc.pick}]`);
      await p.keyboard.press("Enter");
      await sleep(250);
      if (await overlayOpen(p)) { await p.click("#confirm-ok"); }
    }
    await sleep(250);
    o.posts = T.writes().length;
    await T.releaseHeld();
    T.st.detail = Object.assign({}, T.st.detail, T.sc.after || {});
    await sleep(600);
    o.focused_on_answer = await focusedId(p);
    await sleep(3000);   // at least one poll with the new value
    o.focused = await focusedId(p);
    o.on_body = await p.evaluate(() => document.activeElement === document.body
                                 || document.activeElement === null);
  },

  // ---- reduced motion (review iteration 1) ----
  // Open the model sheet and, in the same task, list the animations
  // running on the sheet or its backdrop.
  async sheet_motion(T, o) {
    const p = T.page;
    o.running = await p.evaluate(() => {
      document.getElementById("detail-model-row").click();
      const ov = document.getElementById("overlay");
      return document.getAnimations()
        .filter((a) => a.playState === "running" && a.effect && a.effect.target
                && ov.contains(a.effect.target))
        .map((a) => (a.effect.target.id || a.effect.target.className) + ":"
             + (a.animationName || a.constructor.name));
    });
    await sleep(400);
    o.opened = await overlayOpen(p);
    o.transform = await p.evaluate(() => getComputedStyle(document.getElementById("confirm-modal")).transform);
  },

  // bg_busy with can_force: an in-app question; its OK re-sends with force.
  async mode_bg_busy(T, o) {
    const p = T.page;
    await p.click(`#detail-mode button.mode-seg-btn[data-mode=${T.sc.pick}]`);
    await sleep(300);
    if (await overlayOpen(p) && T.sc.confirm_first) { await p.click("#confirm-ok"); await sleep(400); }
    o.first_posts = T.posts("/perms").length;
    o.question_open = await overlayOpen(p);
    o.tg_confirms = await p.evaluate(() => window.__tg.confirms.length);
    T.sc.responses[T.base + "/perms"] = { status: 200, body: { status: "switched" } };
    if (o.question_open) { await p.click("#confirm-ok"); await sleep(400); }
    o.posts = T.posts("/perms");
  },
};

(async () => {
  const pw = loadPlaywright();
  if (!pw) { console.log(JSON.stringify({ skip: "playwright-core not found" })); return; }
  const launch = { args: ["--no-sandbox", "--disable-gpu"] };
  if (process.env.AIPAGER_CHROMIUM) launch.executablePath = process.env.AIPAGER_CHROMIUM;
  let browser;
  try { browser = await pw.chromium.launch(launch); } catch (e) {
    console.log(JSON.stringify({ skip: "chromium would not start: " + String(e).slice(0, 300) }));
    return;
  }
  const result = { results: {}, errors: [] };
  try {
    const only = process.env.SCENARIO_ONLY ? process.env.SCENARIO_ONLY.split(",") : null;
    for (const [name, sc] of Object.entries(CFG.scenarios)) {
      if (only && !only.includes(name)) continue;
      const out = {};
      await runScenario(browser, sc, out);
      result.results[name] = out;
    }
  } catch (e) {
    result.errors.push("driver: " + (e && e.stack || e));
  } finally {
    await browser.close();
  }
  console.log(JSON.stringify(result));
})();
