// Narrow-phone layout check for the Mini App's running-sessions dialog
// (model and effort for new sessions): the question with its two stacked
// answers, the token warning and the per-session report, each drawn into
// the page's own confirm dialog in a real headless Chromium
// (playwright-core), every language at 320/360/390 px.
//   node miniapp_effort_layout.js <config.json>
// The page is the one GET / serves, loaded by request interception only
// (no socket, no network). Reports: the page scrolling sideways, a piece
// drawn past the dialog's edge, text clipped in its own box, the dialog
// taller than the screen.
// Prints one JSON line: {runs: [{lang, width, problems}], errors}.
const fs = require("fs");
const CFG = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));

function loadPlaywright() {
  for (const t of [process.env.AIPAGER_PLAYWRIGHT_CORE, "playwright-core", "playwright"]) {
    if (!t) continue;
    try { return require(t); } catch (e) { /* next */ }
  }
  return null;
}

// One step of the dialog, as renderNsModal draws it.
function draw(args) {
  const words = args.words;
  const step = args.step;
  const $ = (id) => document.getElementById(id);
  $("overlay").hidden = false;
  $("confirm-modal").hidden = false;
  $("action-menu").hidden = true;
  const title = $("confirm-title");
  const extra = $("confirm-extra");
  const acts = $("confirm-actions");
  const ok = $("confirm-ok");
  const cancel = $("confirm-cancel");
  $("confirm-body").hidden = true;
  extra.innerHTML = "";
  extra.hidden = true;
  acts.classList.remove("is-stacked");
  cancel.hidden = false;
  if (step === "question") {
    title.hidden = false;
    title.textContent = words.question;
    cancel.textContent = words.only;
    ok.textContent = words.also;
    ok.className = "modal-btn";
    acts.classList.add("is-stacked");
  } else if (step === "warning") {
    title.hidden = true;
    const warn = document.createElement("div");
    warn.className = "callout-warning";
    warn.setAttribute("role", "alert");
    const h = document.createElement("p");
    h.className = "callout-title";
    h.textContent = "⚠️ " + words.title;
    warn.appendChild(h);
    for (const w of [words.body, words.cheaper]) {
      const p = document.createElement("p");
      p.textContent = w;
      warn.appendChild(p);
    }
    extra.appendChild(warn);
    extra.hidden = false;
    cancel.textContent = words.cancel;
    ok.textContent = words.go;
    ok.className = "modal-btn is-danger";
    acts.classList.add("is-stacked");
  } else {
    title.hidden = false;
    title.textContent = words.report;
    const box = document.createElement("div");
    box.className = "ns-report";
    const list = document.createElement("ul");
    list.className = "ns-lines";
    for (let i = 0; i < 12; i++) {
      const li = document.createElement("li");
      const n = document.createElement("span");
      n.className = "ns-name";
      n.setAttribute("dir", "ltr");
      n.textContent = "frontend-" + i;
      const w = document.createElement("span");
      w.setAttribute("dir", "auto");
      w.textContent = "✅ " + words.switched;
      li.appendChild(n);
      li.appendChild(w);
      list.appendChild(li);
    }
    box.appendChild(list);
    const note = document.createElement("p");
    note.className = "note";
    note.textContent = words.next;
    box.appendChild(note);
    extra.appendChild(box);
    extra.hidden = false;
    cancel.hidden = true;
    ok.textContent = words.close;
    ok.className = "modal-btn";
  }
}

function measure() {
  const out = [];
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const de = document.documentElement;
  if (de.scrollWidth > vw + 0.5) out.push("page scrolls sideways: " + de.scrollWidth + " > " + vw);
  const modal = document.getElementById("confirm-modal");
  const b = modal.getBoundingClientRect();
  if (b.left < -0.5 || b.right > vw + 0.5) out.push("dialog wider than the screen");
  if (b.height > vh) out.push("dialog taller than the screen: " + b.height);
  for (const el of modal.querySelectorAll("*")) {
    if (el.hidden || el.closest("[hidden]")) continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0) continue;
    if (r.left < b.left - 0.5 || r.right > b.right + 0.5) {
      out.push("past the dialog: " + el.className + " '" + el.textContent.slice(0, 30) + "'");
    }
    const st = getComputedStyle(el);
    if (st.overflowX !== "visible" && el.scrollWidth > el.clientWidth + 1) {
      out.push("clipped: " + el.className + " '" + el.textContent.slice(0, 30) + "'");
    }
  }
  return out;
}

(async () => {
  const pw = loadPlaywright();
  if (!pw) { console.log(JSON.stringify({ skip: "playwright-core not available" })); return; }
  let browser;
  try {
    const opts = { headless: true };
    if (process.env.AIPAGER_CHROMIUM) opts.executablePath = process.env.AIPAGER_CHROMIUM;
    browser = await pw.chromium.launch(opts);
  } catch (e) {
    console.log(JSON.stringify({ skip: "chromium not available: " + String(e).slice(0, 200) }));
    return;
  }
  const runs = [];
  const errors = [];
  try {
    for (const lang of CFG.langs) {
      for (const width of CFG.widths) {
        const page = await browser.newPage({ viewport: { width, height: 900 }, reducedMotion: "reduce" });
        await page.route("**/*", (route) => {
          const url = new URL(route.request().url());
          if (url.pathname === "/") {
            return route.fulfill({ status: 200, contentType: "text/html", body: lang.page });
          }
          return route.fulfill({ status: 404, body: "" });
        });
        try {
          await page.goto("http://aipager.invalid/", { waitUntil: "domcontentloaded" });
          const problems = [];
          for (const step of ["question", "warning", "report"]) {
            await page.evaluate(draw, { words: lang.words, step });
            for (const p of await page.evaluate(measure)) problems.push(step + ": " + p);
            if (CFG.shots) {
              await page.screenshot({ path: CFG.shots + "/" + lang.code + "-" + width + "-" + step + ".png" });
            }
          }
          runs.push({ lang: lang.code, width, problems });
        } catch (e) {
          errors.push(lang.code + "@" + width + ": " + String(e).slice(0, 300));
        }
        await page.close();
      }
    }
  } finally {
    await browser.close();
  }
  console.log(JSON.stringify({ runs, errors }));
})();
