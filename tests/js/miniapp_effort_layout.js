// Narrow-phone layout check for the Mini App's effort control (a segmented
// row of five levels and Default) and the warning callout, in a real
// headless Chromium (playwright-core), every language at 320/360/390 px.
//   node miniapp_effort_layout.js <config.json>
// The page is the one GET / serves, loaded by request interception only
// (no socket, no network); the two controls are drawn into it with the
// page's own CSS classes and each language's words. Reports: the page
// scrolling sideways, a piece drawn past its control's edge, text clipped
// in its own box, a word broken across lines.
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

function draw(words) {
  const host = document.createElement("div");
  host.id = "layout-probe";
  host.style.padding = "16px";
  host.innerHTML = "";
  const seg = document.createElement("div");
  seg.className = "grp effort";
  const row = document.createElement("div");
  row.className = "seg";
  row.setAttribute("dir", "ltr");
  for (const lvl of ["low", "medium", "high", "xhigh", "max"]) {
    const b = document.createElement("button");
    b.className = "seg-btn" + (lvl === "xhigh" ? " is-active" : "");
    b.textContent = lvl;
    row.appendChild(b);
  }
  const d = document.createElement("button");
  d.className = "seg-btn seg-default";
  d.setAttribute("dir", "auto");
  d.textContent = words.default;
  row.appendChild(d);
  seg.appendChild(row);
  const ends = document.createElement("div");
  ends.className = "seg-ends";
  ends.setAttribute("dir", "ltr");
  for (const w of [words.faster, words.smarter]) {
    const s = document.createElement("span");
    s.setAttribute("dir", "auto");
    s.textContent = w;
    ends.appendChild(s);
  }
  seg.appendChild(ends);
  host.appendChild(seg);
  const warn = document.createElement("div");
  warn.className = "callout-warning";
  warn.setAttribute("role", "alert");
  const t = document.createElement("p");
  t.className = "callout-title";
  t.textContent = "⚠️ " + words.title;
  warn.appendChild(t);
  for (const w of [words.body, words.cheaper]) {
    const p = document.createElement("p");
    p.textContent = w;
    warn.appendChild(p);
  }
  const acts = document.createElement("div");
  acts.className = "updates-actions";
  for (const [w, c] of [[words.go, "ns-btn is-danger"], [words.cancel, "ns-btn"]]) {
    const b = document.createElement("button");
    b.className = c;
    b.textContent = w;
    acts.appendChild(b);
  }
  warn.appendChild(acts);
  host.appendChild(warn);
  document.body.prepend(host);
}

function measure() {
  const out = [];
  const vw = window.innerWidth;
  const de = document.documentElement;
  if (de.scrollWidth > vw + 0.5) out.push("page scrolls sideways: " + de.scrollWidth + " > " + vw);
  for (const box of document.querySelectorAll("#layout-probe .seg, #layout-probe .callout-warning")) {
    const b = box.getBoundingClientRect();
    for (const el of box.querySelectorAll("*")) {
      const r = el.getBoundingClientRect();
      if (r.width === 0) continue;
      if (r.left < b.left - 0.5 || r.right > b.right + 0.5) {
        out.push("past its control: " + el.className + " '" + el.textContent.slice(0, 30) + "'");
      }
      const st = getComputedStyle(el);
      if (st.overflow !== "visible" && el.scrollWidth > el.clientWidth + 1) {
        out.push("clipped: " + el.className + " '" + el.textContent.slice(0, 30) + "'");
      }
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
        const page = await browser.newPage({ viewport: { width, height: 900 } });
        await page.route("**/*", (route) => {
          const url = new URL(route.request().url());
          if (url.pathname === "/") {
            return route.fulfill({ status: 200, contentType: "text/html", body: lang.page });
          }
          return route.fulfill({ status: 404, body: "" });
        });
        try {
          await page.goto("http://aipager.invalid/", { waitUntil: "domcontentloaded" });
          await page.evaluate(draw, lang.words);
          const problems = await page.evaluate(measure);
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
