// NR Stock Scanner — single-page dashboard. Routing by hash (#/scan/AMD), data from /api/scan(/stream).
import { DASH, bar, clamp, clear, compact, dateText, h, hideTip, isNum, money, num, pct, price, ring, s, safeUrl, score,
  scoreClass, severityClass, showTip, tag, text, toneClass } from "./util.js";
import { buildChart } from "./chart.js";
import { etfView, moodCard } from "./funds.js";
import { listsView, ownershipCard, scansView, screenerView, timingCard, timingRecordSection, watchButton } from "./timing.js";
import { portfolioButton, portfolioView } from "./portfolio.js";
import { swingsView } from "./swings.js";
import { builderCard, compareButton, compareHash, compareList, compareResult, MAX_COMPARE } from "./compare.js";

const main = document.getElementById("main");
const STAGES = [["resolve", "Resolve the ticker"], ["data", "Load financials and prices"], ["peers", "Find competitors"],
  ["peer_data", "Load competitor data"], ["verify", "Check numbers against official filings"], ["market", "Load market backdrop"], ["fundamentals", "Score fundamentals"],
  ["valuation", "Value each company"], ["technicals", "Build trade plans"], ["verdict", "Compare and decide"], ["timing", "Measure its price cycle and seasons"]];
const EXAMPLES = ["AMD", "NVDA", "MSFT", "SHOP.TO", "RY.TO", "JPM", "CNQ.TO", "COST"];
const ETF_EXAMPLES = ["VFV.TO", "XEQT.TO", "XIU.TO", "ZAG.TO", "SPY", "QQQ"];

// ------------------------------------------------------------------------------------------ state
const store = {
  get(key, fallback) { try { const v = localStorage.getItem(key); return v === null ? fallback : JSON.parse(v); } catch { return fallback; } },
  set(key, value) { try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* storage unavailable */ } },
};
const settings = Object.assign({ account: 100000, riskPct: 1 }, store.get("nrscan.settings", {}));
delete settings.force;                      // the chart plan now runs for every stock; old saved settings had a switch
const cache = new Map();
let runId = 0;
let stream = null;
let activeChart = null;
let current = null;          // { result, selected }

const settingsKey = () => `${settings.account}|${settings.riskPct}`;
const scanUrl = (q, streaming) => `/api/scan${streaming ? "/stream" : ""}?${new URLSearchParams({ q, account_size: String(settings.account), risk_pct: String(settings.riskPct / 100) })}`;

// ------------------------------------------------------------------------------------------ routing
function route() {
  document.querySelectorAll(".mainnav a").forEach((a) => a.classList.toggle("current", a.getAttribute("href") === location.hash.split("?")[0]));
  const m = location.hash.match(/^#\/scan\/(.+)$/);
  if (m) startScan(decodeURIComponent(m[1]));
  else if (location.hash === "#/track") { cancelScan(); showTrackRecord(); }
  else if (location.hash === "#/mood") { cancelScan(); showMood(); }
  else if (location.hash === "#/scans") { cancelScan(); showScans(); }
  else if (location.hash === "#/swings") { cancelScan(); showSwings(); }
  else if (location.hash === "#/screener") { cancelScan(); showScreener(); }
  else if (location.hash === "#/lists") { cancelScan(); showLists(); }
  else if (location.hash.startsWith("#/portfolio")) { cancelScan(); showPortfolio(); }
  else if (location.hash.startsWith("#/compare")) { cancelScan(); showCompare(); }
  else { cancelScan(); showLanding(); }
}
const go = (q) => { const target = `#/scan/${encodeURIComponent(q.trim())}`; if (location.hash === target) route(); else location.hash = target; };

function cancelScan() {
  runId += 1;
  if (stream) { stream.close(); stream = null; }
}

function setView(...nodes) {
  if (activeChart) { activeChart.destroy(); activeChart = null; }
  hideTip();
  clear(main).append(...nodes);
}

// ------------------------------------------------------------------------------------------ scan
function startScan(query) {
  cancelScan();
  const id = runId;
  const input = document.getElementById("search-input");
  if (input && document.activeElement !== input) input.value = query;
  const key = `${query.toUpperCase()}|${settingsKey()}`;
  if (cache.has(key)) { showResult(cache.get(key)); return; }

  const ui = showProgress(query);
  const finish = (result) => { if (id !== runId) return; cache.set(key, result); remember(result); showResult(result); };
  const fail = (error) => { if (id === runId) showError(error, query); };
  streamRequest((streaming) => scanUrl(query, streaming), id, ui, finish, fail, query);
}

/** One scan request with live progress (Server-Sent Events), falling back to a plain request. */
function streamRequest(urlFor, id, ui, finish, fail, query) {
  let gotEvent = false;
  const viaFetch = async () => {
    try {
      const response = await fetch(urlFor(false));
      let body = null;
      try { body = await response.json(); } catch { body = null; }
      if (id !== runId) return;
      if (response.ok && body) finish(body);
      else fail(body && body.message ? body : { code: "internal", message: `The scanner returned an unexpected response (HTTP ${response.status}).`, query, suggestions: [] });
    } catch {
      fail({ code: "offline", message: "The scanner is not reachable. Is it still running? Start it with “uv run nrscan” and reload.", query, suggestions: [] });
    }
  };
  if (!("EventSource" in window)) { viaFetch(); return; }
  const es = new EventSource(urlFor(true));
  stream = es;
  es.addEventListener("progress", (e) => { gotEvent = true; if (id === runId) { try { ui.update(JSON.parse(e.data)); } catch { /* ignore */ } } });
  es.addEventListener("result", (e) => { es.close(); try { finish(JSON.parse(e.data)); } catch { fail({ code: "internal", message: "The scan result could not be read.", query, suggestions: [] }); } });
  es.addEventListener("error", (e) => {
    es.close();
    if (id !== runId) return;
    if (e && typeof e.data === "string" && e.data) { try { fail(JSON.parse(e.data)); } catch { fail({ code: "internal", message: "The scan failed.", query, suggestions: [] }); } return; }
    if (!gotEvent) viaFetch();                      // stream never started: plain request instead
    else fail({ code: "offline", message: "The connection to the scanner dropped during the scan. Try again.", query, suggestions: [] });
  });
}

// ------------------------------------------------------------------------------------------ compare
const compareUrl = (list, streaming) => `/api/scan${streaming ? "/stream" : ""}?${new URLSearchParams({ q: list[0], with: list.slice(1).join(","),
  account_size: String(settings.account), risk_pct: String(settings.riskPct / 100) })}`;

function showCompare() {
  current = null;
  document.title = "Compare companies — NR Stock Scanner";
  const fromHash = decodeURIComponent(location.hash.slice("#/compare".length).replace(/^\//, ""))
    .split(",").map((x) => x.trim().toUpperCase()).filter(Boolean).slice(0, MAX_COMPARE);
  if (fromHash.length) compareList.set(fromHash);
  if (fromHash.length >= 2) { runCompare(fromHash); return; }
  const paint = () => setView(builderCard(compareList.get(), { onChange: paint, onRun: (list) => { location.hash = compareHash(list); } }));
  paint();
}

function runCompare(list) {
  cancelScan();
  const id = runId;
  const key = `compare|${list.join(",")}|${settingsKey()}`;
  const label = list.join(" vs ");
  const fail = (error) => { if (id === runId) showError(error, list[0]); };
  const finish = (result) => {
    if (id !== runId) return;
    if (result?.kind === "etf") { fail({ code: "not_equity", message: `${list[0]} is a fund. The comparison is for companies: remove it from the list.`, suggestions: [] }); return; }
    cache.set(key, result);
    document.title = `${label} — NR Stock Scanner`;
    setView(...compareResult(result, { go, table: () => comparisonSection(result, { searched: false }), change: () => { location.hash = "#/compare"; } }));
  };
  if (cache.has(key)) { finish(cache.get(key)); return; }
  streamRequest((streaming) => compareUrl(list, streaming), id, showProgress(label), finish, fail, label);
}

// ------------------------------------------------------------------------------------------ market mood
let moodRequest = null, moodAt = 0;
function getMood() {
  if (!moodRequest || Date.now() - moodAt > 10 * 60 * 1000) {
    moodAt = Date.now();
    moodRequest = fetch("/api/market-mood").then((r) => (r.ok ? r.json() : null)).catch(() => null);
  }
  return moodRequest;
}

/** A placeholder that fills itself with the mood card once the meter has loaded. */
function moodSlot(options = {}) {
  const slot = h("div", { class: "stack mood-slot" }, moodCard(null, options));
  getMood().then((mood) => { slot.replaceChildren(moodCard(mood, options)); });
  return slot;
}

function showMood() {
  current = null;
  document.title = "Market mood — NR Stock Scanner";
  setView(h("div", { class: "simple" },
    h("section", { class: "card stack" }, h("h2", { text: "Market mood" }),
      h("h1", { style: { "font-size": "clamp(20px, 3vw, 28px)", "line-height": "1.25" }, text: "Are investors fearful or greedy right now?" }),
      h("p", { text: "This meter reads seven signals from the US stock and bond markets — price trends, how many sectors are rising, the VIX “fear index”, and where money is flowing — and puts them on one scale from 0 (extreme fear) to 100 (extreme greed)." })),
    moodSlot({ compact: false })));
}

function showEtf(report) {
  current = { result: report, selected: report.symbol };
  document.title = `${report.symbol} fund check — NR Stock Scanner`;
  const chart = report.chart ? buildChart({ chart: report.chart, technical: null }, {}) : null;
  const nodes = etfView(report, { go, chart, mood: moodSlot({ compact: true }) });
  nodes[0]?.querySelector(".row:last-child")?.append(watchButton(report.symbol), portfolioButton(report.symbol));
  setView(h("div", { class: "simple" }, ...nodes));
  if (chart) activeChart = chart;
}

// ------------------------------------------------------------------------------------------ scans / screener / lists
let scanPoll = null;
async function showScans(force = false) {
  current = null;
  clearTimeout(scanPoll);
  document.title = "Timing scans — NR Stock Scanner";
  let job = null;
  try { const r = await fetch("/api/timing-scan", { method: force ? "POST" : "GET" }); job = r.ok ? await r.json() : null; } catch { job = null; }
  if (location.hash !== "#/scans") return;
  if (!job) { showError({ code: "offline", message: "The scanner is not reachable. Is it still running?", suggestions: [] }, ""); return; }
  if (job.result && (job.state === "ready" || job.state === "running")) {
    const nodes = scansView(job.result, { go, rerun: () => showScans(true) });
    if (job.state === "running") {
      const note = h("div", { class: "notice s-none", "aria-live": "polite", text: `Refreshing in the background: ${job.label} (${Math.round(job.pct)}%)` });
      nodes.splice(1, 0, note);
      const poll = async () => {
        if (location.hash !== "#/scans") return;
        let next = null;
        try { const r = await fetch("/api/timing-scan"); next = r.ok ? await r.json() : null; } catch { next = null; }
        if (location.hash !== "#/scans") return;
        if (next && next.state === "running") { note.textContent = `Refreshing in the background: ${next.label} (${Math.round(next.pct)}%)`; scanPoll = setTimeout(poll, 3000); }
        else showScans();
      };
      scanPoll = setTimeout(poll, 3000);
    }
    setView(h("div", { class: "simple wide" }, ...nodes));
    return;
  }
  if (job.state === "failed") {
    setView(h("section", { class: "errorbox card s-weak" }, h("h1", { text: "The market scan failed" }), h("p", { text: text(job.error) }),
      h("div", null, h("button", { type: "button", class: "btn", text: "Try again", on: { click: () => showScans(true) } }))));
    return;
  }
  const fill = h("i", { style: { width: `${Math.max(2, job.pct || 0)}%` } });
  setView(h("section", { class: "progress card" }, h("h1", { text: "Scanning the market" }),
    h("p", { class: "muted", text: "Every large US and Canadian company: its price cycle, its seasonal windows, and a test of whether either has worked. About a minute the first time each day." }),
    h("div", { class: "meter", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(Math.round(job.pct || 0)), "aria-label": "Market scan progress" }, fill),
    h("p", { class: "muted", "aria-live": "polite", text: text(job.label || "Starting…") })));
  scanPoll = setTimeout(() => { if (location.hash === "#/scans") showScans(); }, 1500);
}

let swingPoll = null;
async function showSwings(force = false) {
  current = null;
  clearTimeout(swingPoll);
  document.title = "Quick swings — NR Stock Scanner";
  let job = null;
  try { const r = await fetch("/api/swings", { method: force ? "POST" : "GET" }); job = r.ok ? await r.json() : null; } catch { job = null; }
  if (location.hash !== "#/swings") return;
  if (!job) { showError({ code: "offline", message: "The scanner is not reachable. Is it still running?", suggestions: [] }, ""); return; }
  if (job.result && (job.state === "ready" || job.state === "running")) {
    const nodes = swingsView(job.result, { go, rerun: () => showSwings(true) });
    if (job.state === "running") {
      const note = h("div", { class: "notice s-none", "aria-live": "polite", text: `Refreshing in the background: ${job.label} (${Math.round(job.pct)}%)` });
      nodes.splice(1, 0, note);
      const poll = async () => {
        if (location.hash !== "#/swings") return;
        let next = null;
        try { const r = await fetch("/api/swings"); next = r.ok ? await r.json() : null; } catch { next = null; }
        if (location.hash !== "#/swings") return;
        if (next && next.state === "running") { note.textContent = `Refreshing in the background: ${next.label} (${Math.round(next.pct)}%)`; swingPoll = setTimeout(poll, 3000); }
        else showSwings();
      };
      swingPoll = setTimeout(poll, 3000);
    }
    setView(h("div", { class: "simple wide" }, ...nodes));
    return;
  }
  if (job.state === "failed") {
    setView(h("section", { class: "errorbox card s-weak" }, h("h1", { text: "The swing scan failed" }), h("p", { text: text(job.error) }),
      h("div", null, h("button", { type: "button", class: "btn", text: "Try again", on: { click: () => showSwings(true) } }))));
    return;
  }
  const fill = h("i", { style: { width: `${Math.max(2, job.pct || 0)}%` } });
  setView(h("section", { class: "progress card" }, h("h1", { text: "Scanning for quick swings" }),
    h("p", { class: "muted", text: "Daily prices for the 450 largest US companies: which are momentum stocks, which have a 2x fund, and how each exit plan did on every past setup. A minute or two the first time each trading day." }),
    h("div", { class: "meter", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(Math.round(job.pct || 0)), "aria-label": "Swing scan progress" }, fill),
    h("p", { class: "muted", "aria-live": "polite", text: text(job.label || "Starting…") })));
  swingPoll = setTimeout(() => { if (location.hash === "#/swings") showSwings(); }, 1500);
}

async function showScreener() {
  current = null;
  document.title = "Screener — NR Stock Scanner";
  let spec = null;
  try { const r = await fetch("/api/screener/spec"); spec = r.ok ? await r.json() : null; } catch { spec = null; }
  if (location.hash !== "#/screener") return;
  if (!spec) { showError({ code: "offline", message: "The scanner is not reachable. Is it still running?", suggestions: [] }, ""); return; }
  setView(h("div", { class: "simple wide" }, ...screenerView(spec, { go })));
}

function showLists() {
  current = null;
  document.title = "Watchlists — NR Stock Scanner";
  setView(h("div", { class: "simple wide" }, ...listsView({ go })));
}

function showPortfolio() {
  current = null;
  document.title = "Portfolio — NR Stock Scanner";
  const add = new URLSearchParams(location.hash.split("?")[1] || "").get("add");
  setView(h("div", { class: "simple wide" }, ...portfolioView({ go, prefill: add ? add.toUpperCase().slice(0, 20) : null })));
}

function remember(result) {
  if (result?.kind === "etf") {
    const recent = store.get("nrscan.recent", []).filter((r) => r.symbol !== result.symbol);
    recent.unshift({ symbol: result.symbol, name: result.name, score: null, grade: "ETF" });
    store.set("nrscan.recent", recent.slice(0, 8));
    return;
  }
  const f = result?.target?.fundamental, c = result?.target?.company;
  if (!c) return;
  const recent = store.get("nrscan.recent", []).filter((r) => r.symbol !== c.symbol);
  recent.unshift({ symbol: c.symbol, name: c.name, score: f?.score ?? null, grade: f?.grade ?? null });
  store.set("nrscan.recent", recent.slice(0, 8));
}

// ------------------------------------------------------------------------------------------ views
function showLanding() {
  current = null;
  document.title = "NR Stock Scanner";
  const recent = store.get("nrscan.recent", []);
  setView(h("section", { class: "landing" },
    h("h1", { text: "Would a senior fund manager buy it — and at what price?" }),
    h("p", { text: "Type a US or Canadian ticker. The scanner scores the business out of 100, builds an entry / stop / take-profit plan only if it scores above 70, runs the same analysis on its three closest competitors, and tells you which of the four is the one to own." }),
    h("div", { class: "steps" },
      [["1", "Fundamental score", "Seven pillars — valuation, profitability, growth, balance sheet, cash-flow quality, capital allocation, outlook — judged on a template that fits the business."],
       ["2", "The 70-point gate", "Only companies scoring above 70 get a trade plan. Everything else is shown, and told why it fell short."],
       ["3", "Trade plan", "Buy zone, ideal entry, stop-loss, TP1–TP3, reward-to-risk and position size from real support and resistance."],
       ["4", "Competitors & verdict", "The three closest rivals, side by side, with a ranked answer."]]
        .map(([n, title, body]) => h("div", { class: "step" }, h("span", { class: "n", text: n }), h("b", { text: title }), h("span", { text: body })))),
    h("p", { class: "small", style: { "max-width": "760px" } }, h("b", { text: "Every report says how far it can be trusted. " }),
      "The figures are compared with the company's official filings, the score is shown as a range instead of a single number, and every call is written into a ",
      h("a", { href: "#/track", text: "track record" }), " you can check later."),
    h("div", { class: "chips", role: "group", "aria-label": "Example tickers" }, EXAMPLES.map((sym) => h("button", { type: "button", class: "chip", text: sym, on: { click: () => go(sym) } }))),
    h("div", { class: "stack", style: { gap: "8px" } }, h("div", { class: "section-title", style: { margin: 0 }, text: "ETFs too — see what a fund holds and whether it is a sound one to own" }),
      h("div", { class: "chips", role: "group", "aria-label": "Example ETFs" }, ETF_EXAMPLES.map((sym) => h("button", { type: "button", class: "chip", text: sym, on: { click: () => go(sym) } })))),
    h("div", { class: "tools" }, [["#/scans", "Timing scans", "Which large companies are at the low of their price swing, or entering a seasonal window — and an honest test of whether that has ever helped."],
      ["#/screener", "Screener", "Filter every US or Canadian company by profit, growth, price, debt and dividends."],
      ["#/compare", "Compare", "Two to five companies side by side, the same checks on each, and which one to choose and why."],
      ["#/swings", "Quick swings", "Short trades in strong US stocks through 2x funds: what to buy at the next open, when to sell, and practice trades that keep score."],
      ["#/lists", "Watchlists", "Your companies and funds in one place, with their cycle, season and insider buying."],
      ["#/portfolio", "Portfolio", "What you own: one company or industry carrying too much, what your funds really hold, a bad year's cost, and you against the S&P 500."]]
      .map(([href, title, body]) => h("a", { class: "tool", href }, h("b", { text: title }), h("span", { text: body })))),
    recent.length ? h("div", { class: "stack" }, h("div", { class: "section-title", text: "Recent scans" }),
      h("div", { class: "chips" }, recent.map((r) => h("button", { type: "button", class: "chip", on: { click: () => go(r.symbol) } }, r.symbol, isNum(r.score) ? h("small", { text: `${Math.round(r.score)} ${r.grade || ""}` }) : r.grade ? h("small", { text: r.grade }) : null)))) : null,
    h("div", { class: "landing-mood" }, moodSlot({ compact: true }))));
}

function showProgress(query) {
  document.title = `Scanning ${query}… — NR Stock Scanner`;
  const fill = h("i", { style: { width: "2%" } });
  const label = h("p", { class: "muted", text: `Resolving ${query}…`, "aria-live": "polite" });
  const items = STAGES.map(([id, name]) => h("li", { dataset: { stage: id }, text: name }));
  setView(h("section", { class: "progress card" },
    h("h1", { text: `Scanning ${query}` }),
    h("div", { class: "meter", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": "2", "aria-label": "Scan progress" }, fill),
    label, h("ul", { class: "stages" }, items),
    h("div", null, h("button", { type: "button", class: "btn small", text: "Cancel", on: { click: () => { location.hash = "#/"; } } }))));
  return {
    update(evt) {
      const p = clamp(Number(evt.pct) || 0, 0, 100);
      fill.style.width = `${p}%`;
      fill.parentElement.setAttribute("aria-valuenow", String(Math.round(p)));
      if (evt.label) label.textContent = evt.label;
      const at = STAGES.findIndex(([id]) => id === evt.stage);
      items.forEach((li, i) => { li.className = evt.stage === "done" || (at >= 0 && i < at) ? "done" : i === at ? "active" : ""; });
    },
  };
}

function showError(error, query) {
  document.title = "Scan failed — NR Stock Scanner";
  const suggestions = Array.isArray(error?.suggestions) ? error.suggestions.filter((x) => x && x.symbol) : [];
  setView(h("section", { class: "errorbox card s-weak" },
    h("h1", { text: { not_found: "No match", not_equity: "Not a company share", unsupported_market: "Market not supported", data_unavailable: "Data unavailable", offline: "Scanner not reachable" }[error?.code] || "The scan failed" }),
    h("p", { text: text(error?.message) }),
    suggestions.length ? h("div", { class: "stack" }, h("div", { class: "section-title", text: "Did you mean" }),
      h("div", { class: "chips", style: { "justify-content": "flex-start" } }, suggestions.map((sg) => h("button", { type: "button", class: "chip", on: { click: () => go(sg.symbol) } }, sg.symbol, h("small", { text: [sg.name, sg.exchange].filter(Boolean).join(" · ") }))))) : null,
    h("div", { class: "row" }, h("button", { type: "button", class: "btn", text: "Try again", on: { click: () => startScan(query) } }), h("a", { class: "btn", href: "#/", style: { display: "inline-grid", "place-items": "center", "text-decoration": "none" }, text: "Back to start" }))));
}

// ------------------------------------------------------------------------------------------ result
function showResult(result) {
  if (result?.kind === "etf") { showEtf(result); return; }
  const stocks = [result.target, ...(result.peers || [])].filter(Boolean);
  if (!stocks.length) { showError({ code: "internal", message: "The scan returned no company.", suggestions: [] }, result?.resolution?.query || ""); return; }
  if (store.get("nrscan.view", "simple") === "simple" && result.plain) { showSimple(result); return; }
  const keep = current && current.result === result ? current.selected : stocks[0].company.symbol;
  current = { result, selected: stocks.some((x) => x.company.symbol === keep) ? keep : stocks[0].company.symbol };
  document.title = `${stocks[0].company.symbol} — NR Stock Scanner`;
  const panelHost = h("div", { class: "stack", id: "stock-panel" });
  const tabs = h("div", { class: "tabs", role: "tablist", "aria-label": "Companies" });
  const cards = h("div", { class: "ranking" });

  const select = (symbol, focusPanel) => {
    current.selected = symbol;
    const stock = stocks.find((x) => x.company.symbol === symbol) || stocks[0];
    [...tabs.children].forEach((t) => { const on = t.dataset.symbol === symbol; t.setAttribute("aria-selected", String(on)); t.tabIndex = on ? 0 : -1; });
    [...cards.children].forEach((c) => c.setAttribute("aria-pressed", String(c.dataset.symbol === symbol)));
    if (activeChart) { activeChart.destroy(); activeChart = null; }
    clear(panelHost).append(...stockPanel(stock, result));
    if (focusPanel) tabs.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  const ranked = [...stocks].sort((a, b) => (a.verdict?.rank ?? 99) - (b.verdict?.rank ?? 99));
  ranked.forEach((stock) => {
    const c = stock.company, f = stock.fundamental, v = stock.verdict || {};
    cards.append(h("button", { type: "button", class: "rank-card", dataset: { symbol: c.symbol }, "aria-pressed": "false", on: { click: () => select(c.symbol, true) } },
      h("div", { class: "head" }, ring(f?.score, { size: 54, gate: f?.gate_threshold ?? 70, label: `${c.symbol} fundamental score` }),
        h("div", { style: { "min-width": "0" } },
          h("div", { class: "row", style: { gap: "8px" } }, h("span", { class: "rank", text: `#${v.rank ?? "–"}` }), h("span", { class: "sym", text: c.symbol }), c.is_target ? tag("your search") : null),
          h("div", { class: "name", text: text(c.name) }))),
      h("div", { class: "row", style: { gap: "6px" } }, tag(text(v.rating_label), toneClass(v.tone), true), f?.grade ? tag(`Grade ${f.grade}`) : null,
        String(stock.trust?.score_range?.state || "").startsWith("borderline") ? tag("On the pass mark", "s-mixed") : null),
      h("div", { class: "line", text: text(v.headline) })));
  });
  stocks.forEach((stock) => {
    const c = stock.company, f = stock.fundamental;
    const passed = !!f?.passed_gate;
    tabs.append(h("button", { type: "button", class: "tab", role: "tab", dataset: { symbol: c.symbol }, "aria-selected": "false", on: { click: () => select(c.symbol, false) } },
      h("span", { class: `dot ${passed ? "s-strong" : "s-weak"}`, "aria-hidden": "true" }), h("span", { class: "sym", text: c.symbol }),
      h("span", { class: "num muted", text: isNum(f?.score) ? f.score.toFixed(1) : DASH }), h("span", { class: "sr-only", text: passed ? "passed the gate" : "did not pass the gate" })));
  });
  tabs.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    const list = [...tabs.children], i = list.findIndex((t) => t.getAttribute("aria-selected") === "true");
    const next = list[(i + (e.key === "ArrowRight" ? 1 : list.length - 1)) % list.length];
    select(next.dataset.symbol, false); next.focus(); e.preventDefault();
  });

  const verdict = result.verdict || {};
  const res = result.resolution || {};
  setView(
    viewToolbar(result, "full"),
    h("section", { class: `card verdict ${verdict.none_qualify ? "s-mixed" : "s-strong"}`, "aria-labelledby": "verdict-h" },
      h("div", { class: "spread" }, h("div", { class: "section-title", style: { margin: 0 }, text: "Verdict" }),
        h("div", { class: "row small muted" }, res.note ? h("span", { text: res.note }) : null,
          (res.alternatives || []).filter((a) => a && a.symbol).slice(0, 3).map((a) => h("button", { type: "button", class: "chip", title: text(a.note), on: { click: () => go(a.symbol) } }, a.symbol, a.exchange ? h("small", { text: a.exchange }) : null)))),
      h("h1", { id: "verdict-h", text: text(verdict.headline) }),
      verdict.narrative ? h("p", { text: verdict.narrative }) : null,
      verdict.head_to_head ? h("p", null, h("b", { text: "Head to head. " }), verdict.head_to_head) : null,
      (verdict.what_would_change || []).length ? h("div", null, h("div", { class: "section-title", text: "What would change this" }), h("ul", { class: "bullets" }, verdict.what_would_change.map((x) => h("li", { text: x })))) : null),
    h("section", { "aria-label": "Ranking" }, cards, result.peer_note ? h("p", { class: "small muted", style: { "margin-top": "8px" }, text: result.peer_note }) : null),
    h("section", { class: "stack", "aria-label": "Company analysis" }, tabs, panelHost),
    comparisonSection(result), timingCard(result.timing), ownershipCard(result.ownership), marketSection(result), moodSlot({ compact: true }), footerSection(result));
  select(current.selected, false);
}

// ------------------------------------------------------------------------------------------ simple report
function viewToolbar(result, mode) {
  const q = result?.resolution?.symbol || result?.resolution?.query || "";
  const params = new URLSearchParams({ q, account_size: String(settings.account), risk_pct: String(settings.riskPct / 100) });
  return h("div", { class: "viewbar" },
    h("a", { class: "btn primary", href: `/api/report.pdf?${params}`, download: "" },
      s("svg", { viewBox: "0 0 24 24", width: 16, height: 16, "aria-hidden": "true" }, s("path", { d: "M12 4v11m0 0l-4-4m4 4l4-4M5 19h14", fill: "none", stroke: "currentColor", "stroke-width": 2, "stroke-linecap": "round", "stroke-linejoin": "round" })),
      "Download report (PDF)"),
    h("button", { type: "button", class: "btn", text: mode === "simple" ? "Show full analysis" : "Show simple report",
      on: { click: () => { store.set("nrscan.view", mode === "simple" ? "full" : "simple"); showResult(result); window.scrollTo(0, 0); } } }),
    q ? watchButton(q) : null,
    q ? portfolioButton(q) : null,
    q ? compareButton(q) : null,
    h("span", { class: "small muted", text: mode === "simple" ? "The simple report explains the result in plain words. The full analysis shows every number behind it." : "You are looking at the full analysis." }));
}

// ------------------------------------------------------------------------------------------ key prices
const LEVEL_TONE = { buy: "s-strong", target: "s-strong", support: "s-strong", stop: "s-weak", limit: "s-mixed", resistance: "s-mixed", now: "s-none" };

/** Where to buy, where to stop buying, where to get out, where to take profit — as one price list. */
function keyPrices(p) {
  const rows = p.levels || [];
  if (rows.length < 2) return null;
  return h("div", { class: "stack keyprices", style: { gap: "8px" } },
    h("h3", { class: "sub", style: { margin: "6px 0 0" }, text: text(p.levels_title) }),
    p.levels_intro ? h("div", { class: `notice ${toneClass(p.levels_tone)}`, text: p.levels_intro }) : null,
    h("div", { class: "tablewrap" }, h("table", { class: "levels-table" },
      h("thead", null, h("tr", null, ["What", "Price", "What it means"].map((x) => h("th", { scope: "col", text: x })))),
      h("tbody", null, rows.map((r) => h("tr", { class: LEVEL_TONE[r.kind] || "s-none" },
        h("th", { scope: "row" }, h("span", { class: "dot", "aria-hidden": "true" }), text(r.label)),
        h("td", { class: "num price", text: text(r.price) }), h("td", { class: "why", text: text(r.note) })))))));
}

// ------------------------------------------------------------------------------------------ reliability
const CHECK_MARK = { pass: ["✓", "s-strong", "Passed"], warn: ["!", "s-mixed", "Note"], fail: ["✕", "s-weak", "Failed"], skip: ["–", "s-none", "Not checked"] };
const TRUST_TONE = { high: "s-strong", medium: "s-mixed", low: "s-weak", blocked: "s-weak" };

/** 0-100 bar with the score, the pass mark and (when known) the band the score is likely to stay in. */
function rangeScoreBar(value, low, high, gate) {
  const el = bar(value, { gate, marker: gate });
  if (isNum(low) && isNum(high) && high > low) {
    el.style.position = "relative";
    el.append(h("span", { class: "band", "aria-hidden": "true", style: { left: `${clamp(low, 0, 100)}%`, width: `${clamp(high, 0, 100) - clamp(low, 0, 100)}%` } }));
    el.setAttribute("aria-label", `Score ${Math.round(value)}, likely range ${Math.round(low)} to ${Math.round(high)}, pass mark ${gate}`);
  }
  return el;
}

function checkList(checks) {
  const order = { fail: 0, warn: 1, pass: 2, skip: 3 };
  const rows = [...(checks || [])].sort((a, b) => (order[a.status] ?? 9) - (order[b.status] ?? 9));
  return h("ul", { class: "checks" }, rows.map((c) => { const [mark, cls, word] = CHECK_MARK[c.status] || CHECK_MARK.skip;
    return h("li", { class: cls }, h("span", { class: "mark", "aria-hidden": "true", text: mark }), h("div", null,
      h("b", { text: text(c.title) }), h("span", { class: "sr-only", text: ` (${word})` }), c.detail ? h("div", { class: "muted", text: c.detail }) : null)); }));
}

/** "How reliable is this report?" — the four questions, the checks behind them, and what has been tested. */
function trustCard(t) {
  if (!t || !(t.points || []).length) return null;
  const checks = t.checks || [];
  const ran = checks.filter((c) => c.status !== "skip"), ok = ran.filter((c) => c.status === "pass");
  const url = safeUrl(t.sourceUrl);
  return h("section", { class: `card stack trust ${TRUST_TONE[t.level] || "s-none"}`, "aria-labelledby": "trust-h" },
    h("div", { class: "spread" }, h("h2", { id: "trust-h", style: { margin: 0 }, text: "How reliable is this report?" }), tag(text(t.label), TRUST_TONE[t.level] || "plain", true)),
    h("p", { class: "lead", text: text(t.headline) }),
    h("div", { class: "rc" }, t.points.map((pt) => h("div", { class: `rc-row ${toneClass(pt.tone)}` },
      h("div", { class: "q", text: text(pt.question) }), h("div", { class: "a wide" }, h("b", { style: { color: "var(--ink)" }, text: text(pt.answer) }), h("div", { text: text(pt.text) }))))),
    t.history ? h("div", { class: "notice s-none", text: t.history }) : null,
    checks.length ? h("details", null, h("summary", { class: "linklike", text: `Show the ${ran.length} checks we ran (${ok.length} passed)` }),
      checkList(checks),
      t.source ? h("p", { class: "small muted", style: { "margin-top": "10px" } }, t.source, url ? " " : null, url ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer", text: "See the filings yourself." }) : null) : null) : null,
    (t.evidence || []).length ? h("details", null, h("summary", { class: "linklike", text: "What has been tested about this method — and what has not" }),
      h("ul", { class: "bullets", style: { "margin-top": "10px" } }, t.evidence.map((e) => h("li", { text: e }))),
      h("p", { class: "small", style: { "margin-top": "8px" } }, h("a", { href: "#/track", text: "Open the track record" }), " to see every call this scanner has made and what happened next.")) : null);
}

async function showTrackRecord() {
  current = null;
  document.title = "Track record — NR Stock Scanner";
  setView(h("section", { class: "progress card" }, h("h1", { text: "Track record" }), h("p", { class: "muted", text: "Grading past calls against today's prices…" })));
  let rec = null, timingRec = null;
  const timingLoad = fetch("/api/timing-record").then((r) => (r.ok ? r.json() : null)).catch(() => null);
  try { const response = await fetch("/api/track-record"); rec = response.ok ? await response.json() : null; } catch { rec = null; }
  timingRec = await timingLoad;
  if (location.hash !== "#/track") return;
  if (!rec) { showError({ code: "offline", message: "The track record could not be loaded. Is the scanner still running?", suggestions: [] }, ""); return; }
  const calls = rec.recent || [];
  const outcome = (c) => (!isNum(c.stock_return) ? "s-none" : c.stock_return >= 0 ? "s-strong" : "s-weak");
  setView(h("div", { class: "simple" },
    h("section", { class: "card stack" }, h("h2", { text: "Track record" }),
      h("h1", { style: { "font-size": "clamp(20px, 3vw, 28px)", "line-height": "1.25" }, text: "Has this scanner been right?" }),
      h("p", { text: "A method earns trust by being right afterwards, not by sounding sure beforehand. Every company the scanner analyses is written down on the day — score, answer and price — and cannot be changed later. Once a call is " + (rec.min_days || 30) + " days old it is graded here against what the share price actually did, next to the market as a whole." }),
      h("div", { class: "notice s-none" }, h("b", { text: text(rec.headline) }))),
    (rec.groups || []).length ? h("section", { class: "card stack" }, h("h2", { text: "Results so far" }),
      h("div", { class: "rc" }, rec.groups.map((g) => h("div", { class: `rc-row ${isNum(g.avg_excess) ? (g.id === "failed" ? (g.avg_excess <= 0 ? "s-strong" : "s-weak") : (g.avg_excess >= 0 ? "s-strong" : "s-weak")) : "s-none"}` },
        h("div", { class: "q", text: text(g.label) }), h("div", { class: "a wide", text: text(g.text) })))),
      h("p", { class: "small muted", text: "The method is working if companies that passed do better than the market, and companies that did not pass do no better than it." })) : null,
    calls.length ? h("section", { class: "card stack" }, h("h2", { text: `Every call (${rec.calls})` }),
      h("div", { class: "tablewrap" }, h("table", null,
        h("thead", null, h("tr", null, ["Date", "Company", "Score", "What we said", "Price then", "Price now", "Share since", "Market since", "Buy plan"].map((x) => h("th", { scope: "col", text: x })))),
        h("tbody", null, calls.map((c) => h("tr", null,
          h("td", { class: "num", text: text(c.date) }),
          h("td", null, h("button", { type: "button", class: "linklike", on: { click: () => go(c.symbol) } }, h("b", { class: "num", text: c.symbol })), h("span", { class: "why", text: text(c.name) })),
          h("td", { class: "num", text: score(c.score) }), h("td", { text: text(c.answer) }),
          h("td", { class: "num", text: price(c.price, c.currency) }), h("td", { class: "num", text: price(c.price_now, c.currency) }),
          h("td", { class: `num ${outcome(c)}`, style: { color: "var(--ci)" }, text: pct(c.stock_return, 1, true) }),
          h("td", { class: "num", text: pct(c.market_return, 1, true) }),
          h("td", { text: c.plan ? c.plan : c.graded ? DASH : `${DASH} (too new to grade)` }))))))) : null,
    timingRecordSection(timingRec, { go }),
    h("footer", { class: "foot" }, (rec.notes || []).map((n) => h("div", { text: n })),
      h("div", { text: "The record is kept on this computer only. It is a diary of real calls, not a back-test, and it proves nothing until there are a few dozen graded calls." }))));
}

function showSimple(result) {
  const p = result.plain, stock = result.target;
  current = { result, selected: stock.company.symbol };
  document.title = `${p.symbol} report — NR Stock Scanner`;
  const tone = toneClass(p.answer_tone);
  const chart = buildChart(stock, { simple: true });
  const list = (items, empty) => ((items || []).length ? h("ul", { class: "bullets" }, items.map((x) => h("li", { text: x }))) : h("p", { class: "muted", text: empty }));
  const res = result.resolution || {};
  setView(h("div", { class: "simple" },
    h("section", { class: `card verdict answer ${tone}`, "aria-labelledby": "answer-h" },
      h("div", { class: "section-title", style: { margin: 0 }, text: "Should you buy it?" }),
      h("h1", { id: "answer-h", text: text(p.answer) }),
      h("p", { text: text(p.answer_reason) }),
      h("div", { class: "row small muted" }, h("b", { style: { color: "var(--ink)" }, text: `${text(p.name)} (${text(p.symbol)})` }), h("span", { text: `Share price ${text(p.price_text)} at the close` }), p.extended_text ? h("span", { text: p.extended_text }) : null, h("span", { text: text(p.date) }),
        res.note ? h("span", { text: res.note }) : null),
      viewToolbar(result, "simple")),
    entryCard(stock.entry),
    trustCard({ level: p.trust_level, label: p.trust_label, headline: p.trust_headline, points: p.trust_points, checks: p.trust_checks,
      source: p.trust_source, sourceUrl: p.trust_source_url, history: p.history_text, evidence: p.evidence }),
    h("section", { class: "card stack" }, h("h2", { text: "The score" }),
      h("div", { class: "scoreline" }, ring(p.score, { size: 96, gate: p.gate, label: "Score" }),
        h("div", { class: "stack", style: { gap: "8px" } }, h("p", null, h("b", { text: text(p.score_text) })),
          rangeScoreBar(p.score, p.score_low, p.score_high, p.gate),
          h("div", { class: "small muted", text: `The line marks ${p.gate}, the pass mark.${p.score_range_text ? " The shaded band is the likely range." : ""}` }),
          p.score_range_text ? h("div", { class: "small", text: p.score_range_text }) : null)),
      p.what_it_does ? h("div", null, h("h3", { class: "sub", text: "What the company does" }), h("p", { text: p.what_it_does })) : null),
    (p.report_card || []).length ? h("section", { class: "card stack" }, h("h2", { text: "Report card" }),
      h("div", { class: "rc" }, p.report_card.map((r) => h("div", { class: `rc-row ${toneClass(r.tone)}` },
        h("div", { class: "q", text: text(r.question) }), h("div", null, tag(text(r.rating), r.rating === "Not rated" ? "plain" : toneClass(r.tone), true)), h("div", { class: "a", text: text(r.explanation) }))))) : null,
    h("section", { class: "card stack" }, h("h2", { text: "Is the price fair?" }),
      h("div", { class: `notice ${toneClass(p.price_tone)}`, text: text(p.price_check) }),
      stock.valuation?.fair_value && stock.valuation.fair_value.reliable !== false ? fairValueBar(stock.valuation.fair_value) : null),
    h("section", { class: "card" }, h("div", { class: "cases" },
      h("div", { class: "case s-strong" }, h("h4", null, h("span", { class: "dot", style: { display: "inline-block", "margin-right": "6px" } }), "What is good"), list(p.good, "Nothing stands out.")),
      h("div", { class: "case s-weak" }, h("h4", null, h("span", { class: "dot", style: { display: "inline-block", "margin-right": "6px" } }), "What to watch out for"), list(p.watch_out, "Nothing serious.")))),
    h("section", { class: "card stack" }, h("h2", { text: "What to do" }),
      h("div", { class: `notice ${toneClass(p.plan_tone)}` }, h("b", { text: text(p.plan_title) }), h("div", { text: text(p.plan_intro) })),
      (p.plan_steps || []).length ? h("div", { class: "plain-steps" }, p.plan_steps.map((st) => h("div", { class: "plain-step" }, h("div", { class: "t", text: text(st.title) }), h("div", { text: text(st.text) })))) : null,
      keyPrices(p),
      h("div", { class: "small muted", text: (p.levels || []).length > 1 ? "The share price over time. Coloured lines mark the key prices listed above." : "The share price over time." }), chart.element),
    timingCard(result.timing),
    ownershipCard(result.ownership),
    moodSlot({ compact: true }),
    (p.peers || []).length > 1 ? h("section", { class: "card stack" }, h("h2", { text: "How it compares with its competitors" }),
      p.best_pick ? h("p", { text: p.best_pick }) : null,
      h("div", { class: "tablewrap" }, h("table", null,
        h("thead", null, h("tr", null, ["Company", "Score", "Passes?", "Price", "Our view"].map((x) => h("th", { scope: "col", text: x })))),
        h("tbody", null, p.peers.map((peer) => h("tr", null,
          h("td", null, h("button", { type: "button", class: "linklike", on: { click: () => go(peer.symbol) }, title: `Scan ${peer.symbol}` }, h("b", { class: "num", text: peer.symbol })), peer.is_target ? h("span", { class: "small muted", text: "  (your search)" }) : null, h("span", { class: "why", text: text(peer.name) })),
          h("td", { class: "num", text: `${score(peer.score)} (${text(peer.grade)})` }), h("td", null, peer.reliable === false ? tag("Can't say", "s-weak", true) : peer.borderline ? tag(peer.passed ? "Only just" : "Just short", "s-mixed", true) : tag(peer.passed ? "Yes" : "No", peer.passed ? "s-strong" : "s-weak", true)),
          h("td", { text: text(peer.price_view) }), h("td", { text: text(peer.one_liner) }))))))) : null,
    (p.glossary || []).length ? h("section", { class: "card" }, h("details", null, h("summary", { class: "section-title", style: { cursor: "pointer", margin: 0 }, text: "Words used in this report" }),
      h("dl", { class: "glossary" }, p.glossary.flatMap((g) => [h("dt", { text: g.term }), h("dd", { text: g.meaning })])))) : null,
    h("footer", { class: "foot" }, h("div", { text: text(p.disclaimer) }))));
  activeChart = chart;
}

// ------------------------------------------------------------------------------------------ stock panel
function stockPanel(stock, result) {
  const sections = [["sec-trust", "Reliability", trustSection(stock, result)], ["sec-fund", "Fundamentals", fundamentalSection(stock)], ["sec-hist", "Financials", historySection(stock)],
    ["sec-val", "Valuation", valuationSection(stock)], ["sec-tech", "Technicals & plan", technicalSection(stock, result)],
    ["sec-risk", "Risk & news", riskSection(stock)]].filter((x) => x[2]);
  sections.forEach(([id, , el]) => { el.id = id; });
  return [headerSection(stock), entryCard(stock.entry),
    h("nav", { class: "subnav", "aria-label": "Sections" }, sections.map(([id, label]) => h("button", { type: "button", class: "btn small", text: label, on: { click: () => document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" }) } }))),
    ...sections.map((x) => x[2])];
}

// ------------------------------------------------------------------------------------------ entry price
const ENTRY_TONE = { buy: "s-strong", wait: "s-mixed", below_bar: "s-weak", none: "s-none" };
const ENTRY_BOX = { buy: "entry", support: "entry", stop: "stop", target: "tp", signal: "signal" };

/** The entry price of one stock, whatever its score: the price, its stop-loss and first target, and what the
 * scanner itself says about buying. Built by the server; null for an old saved scan that has none. */
function entryCard(e) {
  if (!e) return null;
  return h("section", { class: `card stack entrybox ${ENTRY_TONE[e.state] || "s-none"}`, "aria-label": "Entry price" },
    h("h2", { text: "Entry price" }),
    h("div", { class: "entry-h", text: text(e.headline) }),
    e.status ? h("p", { class: "small", text: e.status }) : null,
    (e.rows || []).length ? h("div", { class: "levels" }, e.rows.map((r) => h("div", { class: `lvl ${ENTRY_BOX[r.kind] || ""}` },
      h("div", { class: "k", text: text(r.label) }), h("div", { class: "v", text: text(r.price) }), r.note ? h("div", { class: "d", text: r.note }) : null))) : null);
}

function trustSection(stock, result) {
  const t = stock.trust;
  if (!t) return null;
  const o = t.official || {}, r = t.score_range;
  const card = trustCard({ level: t.level, label: t.label, headline: t.headline, points: t.points, checks: t.checks,
    source: o.available ? `Figures compared with the ${o.form || "filing"}${o.filed ? ` filed on ${dateText(o.filed)}` : ""} at SEC EDGAR (${text(o.entity)}).` : `No comparison with official filings: ${text(o.reason)}.`,
    sourceUrl: o.url, history: t.history?.text, evidence: stock.company.is_target ? result.plain?.evidence : null });
  if (card && r) card.append(h("div", { class: "stack", style: { gap: "6px" } }, h("h3", { class: "sub", style: { margin: "4px 0 0" }, text: "Score range" }),
    rangeScoreBar(r.score, r.low, r.high, r.gate), h("ul", { class: "bullets small" }, (r.drivers || []).map((d) => h("li", { text: d })))));
  return card;
}

function rangeBar(low, high, value, currency) {
  if (!isNum(low) || !isNum(high) || high <= low) return null;
  const pos = isNum(value) ? clamp(((value - low) / (high - low)) * 100, 0, 100) : null;
  return h("div", null, h("div", { class: "rangebar", role: "img", "aria-label": `52-week range ${price(low, currency)} to ${price(high, currency)}, now ${price(value, currency)}` },
    h("div", { class: "track" }), pos !== null ? h("div", { class: "mark", style: { left: `${pos}%` } }) : null),
    h("div", { class: "rangelabels" }, h("span", { text: price(low, currency) }), h("span", { text: "52-week range" }), h("span", { text: price(high, currency) })));
}

/** "After hours $521.20 ▼ 2.41% · Nov 13, 7:59 PM EST" — only when Yahoo has an extended-hours trade. */
function extendedLine(c) {
  if (!isNum(c.extended_price) || !c.extended_session) return null;
  const up = isNum(c.extended_change_pct) && c.extended_change_pct >= 0;
  return h("div", { class: `small ext ${up ? "s-strong" : "s-weak"}` },
    h("b", { text: `${c.extended_session} ${price(c.extended_price, c.currency)} ` }),
    isNum(c.extended_change_pct) ? h("span", { style: { color: "var(--ci)" }, text: `${up ? "▲" : "▼"} ${pct(Math.abs(c.extended_change_pct), 2)}` }) : null,
    c.extended_time ? h("span", { class: "muted", text: ` · ${c.extended_time}` }) : null);
}

const fact = (label, value) => h("div", { class: "fact" }, h("dt", { text: label }), h("dd", { text: value }));

function headerSection(stock) {
  const c = stock.company, dq = stock.data_quality || {};
  const ccy = c.currency;
  const up = isNum(c.change_pct) && c.change_pct >= 0;
  return h("section", { class: "card" },
    h("div", { class: "stock-head" },
      h("div", null,
        h("h2", null, text(c.name), " ", h("span", { class: "num muted", text: `(${c.symbol})` })),
        h("div", { class: "row small", style: { "margin-top": "6px" } }, tag(text(c.exchange_name || c.exchange)), c.sector ? tag(c.sector) : null, c.industry ? tag(c.industry) : null,
          c.currency !== c.financial_currency ? tag(`Trades ${c.currency} · reports ${c.financial_currency}`, "s-mixed") : null,
          tag(`Data quality: ${text(dq.label)}`, isNum(dq.confidence) ? scoreClass(dq.confidence, 55) : "plain")),
        c.peer_reason ? h("p", { class: "small muted", style: { "margin-top": "8px" } }, h("b", { text: "Why it is a competitor: " }), c.peer_reason) : null),
      h("div", { class: "priceblock" },
        h("div", { class: "p", text: price(c.price, ccy) }),
        h("div", { class: `small ${isNum(c.change_pct) ? (up ? "s-strong" : "s-weak") : ""}` }, h("span", { style: { color: "var(--ci)" }, text: isNum(c.change_pct) ? `${up ? "▲" : "▼"} ${pct(Math.abs(c.change_pct), 2)} on the day` : "" })),
        h("div", { class: "small muted", text: c.price_as_of ? `Regular close ${c.price_as_of}` : "" }),
        extendedLine(c))),
    h("dl", { class: "facts" },
      fact("Market cap", money(c.market_cap, ccy)), fact("Avg daily value", money(c.avg_dollar_volume, ccy)), fact("Beta", num(c.beta, 2)),
      fact("Dividend yield", pct(c.dividend_yield, 2)), fact("Next earnings", dateText(c.next_earnings_date)), fact("Employees", isNum(c.employees) ? c.employees.toLocaleString("en-US") : DASH)),
    rangeBar(c.fifty_two_week_low, c.fifty_two_week_high, c.price, ccy),
    (stock.warnings || []).length ? h("div", { class: "stack", style: { "margin-top": "12px", gap: "6px" } }, stock.warnings.map((w) => h("div", { class: "notice s-mixed", text: w }))) : null);
}

// ---- metrics table shared by pillars, technical components and risk
function metricsTable(metrics, gate = 70) {
  const rows = (metrics || []).map((m) => h("tr", null,
    h("td", null, h("span", { text: text(m.name), title: text(m.formula) }), m.formula ? h("span", { class: "why", text: m.formula }) : null),
    h("td", { class: "n" }, m.value === null && m.reason && m.display === DASH ? h("span", { class: "muted", text: DASH }) : text(m.display), m.period ? h("span", { class: "why", text: m.period }) : null),
    h("td", { class: "n" }, isNum(m.score) ? h("div", { class: "scorecell" }, h("span", { text: score(m.score) }), bar(m.score, { gate })) : h("span", { class: "muted", text: "n/a" })),
    h("td", null, text(m.interpretation || (m.reason ? `Not available — ${m.reason}` : DASH)), isNum(m.weight) && m.weight > 0 ? h("span", { class: "why", text: `weight ${m.weight}` }) : null)));
  return h("table", null, h("thead", null, h("tr", null, h("th", { scope: "col", text: "Metric" }), h("th", { scope: "col", class: "n", text: "Value" }), h("th", { scope: "col", class: "n", text: "Score" }), h("th", { scope: "col", text: "Reading" }))),
    h("tbody", null, rows.length ? rows : h("tr", null, h("td", { colspan: "4", class: "muted", text: "No metrics." }))));
}

function pillarRow(p, gate = 70) {
  return h("details", { class: "pillar" },
    h("summary", null,
      h("span", { class: "pname" }, text(p.name), h("small", { text: `weight ${num(p.weight, 1)}% · data ${pct(p.coverage, 0)}` })),
      h("span", { class: "num", style: { "font-weight": "700", "text-align": "right" }, text: p.sufficient === false ? "n/a" : score(p.score) }),
      bar(p.sufficient === false ? null : p.score, { gate, marker: gate }),
      h("span", { class: "psum", text: text(p.summary) })),
    h("div", { class: "body" }, metricsTable(p.metrics, gate)));
}

function flagList(flags) {
  const icons = { critical: "⛔", warning: "⚠", info: "ℹ" };
  return h("div", { class: "stack", style: { gap: "8px" } }, (flags || []).map((f) => h("div", { class: `flag ${severityClass(f.severity)}` },
    h("span", { "aria-hidden": "true", text: icons[f.severity] || "•" }),
    h("div", null, h("b", null, text(f.title), " ", h("span", { class: "small muted", text: `(${text(f.severity)})` })), h("span", { text: text(f.message) }),
      h("div", { class: "ev" }, [f.evidence, f.penalty ? `−${f.penalty} pts` : null, isNum(f.cap) ? `score capped at ${f.cap}` : null].filter(Boolean).join(" · "))))));
}

function fundamentalSection(stock) {
  const f = stock.fundamental;
  if (!f) return null;
  const gate = f.gate_threshold ?? 70;
  const passed = !!f.passed_gate;
  return h("section", { class: "card stack" },
    h("h2", { text: "Fundamental score" }),
    h("div", { class: "scoreblock" },
      h("div", { style: { display: "grid", "justify-items": "center", gap: "8px" } },
        ring(f.score, { size: 170, gate, big: true, caption: `Grade ${text(f.grade)}`, label: "Fundamental score" }),
        h("span", { class: `tag ${passed ? "s-strong" : "s-weak"}` }, h("i", { class: "dot" }), h("span", { class: "gate", text: passed ? `PASSED — ABOVE ${gate}` : `NOT PASSED — NEEDS > ${gate}` }))),
      h("div", { class: "stack" },
        h("p", { text: text(f.summary) }),
        h("div", { class: "row small" }, tag(`Scored as: ${text(f.template_label)}`), tag(`Confidence ${num(f.confidence, 0)}%`, scoreClass(f.confidence, 55)), tag(`Data coverage ${pct(f.coverage, 0)}`),
          isNum(f.base_score) && Math.abs(f.base_score - f.score) > 0.05 ? tag(`Pillars ${f.base_score.toFixed(1)} → ${f.score.toFixed(1)} after flags`, "s-mixed") : null),
        (f.key_figures || []).length ? h("dl", { class: "facts", style: { "margin-top": "2px" } }, f.key_figures.map((m) => fact(text(m.name), text(m.display)))) : null)),
    h("div", null, h("h3", { class: "sub", text: "Pillars — the line marks the 70 gate; open one to see every metric" }), (f.pillars || []).map((p) => pillarRow(p, gate))),
    (f.flags || []).length ? h("div", null, h("h3", { class: "sub", text: "Red flags" }), flagList(f.flags)) : null,
    h("div", { class: "cases" },
      caseBlock("Strengths", f.strengths, "s-strong"), caseBlock("Weaknesses", f.weaknesses, "s-weak"),
      caseBlock("Bull case", f.bull_case, "s-strong"), caseBlock("Bear case", f.bear_case, "s-weak")),
    (f.composites || []).length ? h("div", null, h("h3", { class: "sub", text: "Forensic checks" }), h("div", { class: "composites" }, f.composites.map(compositeCard))) : null,
    (f.notes || []).length ? h("ul", { class: "bullets small" }, f.notes.map((n) => h("li", { text: n }))) : null);
}

function caseBlock(title, items, cls) {
  return h("div", { class: `case ${cls}` }, h("h4", null, h("span", { class: "dot", style: { display: "inline-block", "margin-right": "6px" } }), title),
    (items || []).length ? h("ul", { class: "bullets" }, items.map((x) => h("li", { text: x }))) : h("p", { class: "muted small", text: "Nothing stands out." }));
}

function compositeCard(c) {
  return h("div", { class: `composite ${toneClass(c.tone)}` },
    h("div", { class: "spread" }, h("b", { text: text(c.name) }), c.applicable === false ? tag("not applicable") : tag(text(c.zone), toneClass(c.tone), true)),
    c.applicable === false ? h("p", { class: "muted small", text: text(c.reason) }) : h("div", { class: "big", text: text(c.display) }),
    c.scale ? h("div", { class: "small muted", text: c.scale }) : null,
    c.interpretation ? h("p", { class: "small", text: c.interpretation }) : null,
    (c.checks || []).length ? h("details", null, h("summary", { class: "small muted", text: "Show the checks" }),
      h("ul", null, c.checks.map((k) => h("li", null, h("span", { "aria-hidden": "true", text: k.passed === true ? "✓" : k.passed === false ? "✗" : "·" }),
        h("span", null, text(k.name), k.detail ? h("span", { class: "muted", text: ` — ${k.detail}` }) : null, h("span", { class: "sr-only", text: k.passed === true ? " (pass)" : k.passed === false ? " (fail)" : "" })))))) : null);
}

// ---- financial history: small multiples of bar charts (one measure each, one axis each)
function miniBars(title, rows, key, currency, asPct = false) {
  const data = rows.map((r) => ({ label: r.label, v: r[key] })).filter((d) => isNum(d.v));
  if (data.length < 2) return null;
  const W = 240, H = 120, top = 8, bottom = 18, innerH = H - top - bottom;
  const max = Math.max(0, ...data.map((d) => d.v)), min = Math.min(0, ...data.map((d) => d.v));
  const span = max - min || 1, y = (v) => top + ((max - v) / span) * innerH;
  const step = W / data.length, bw = Math.min(26, step * 0.62);
  const fmt = (v) => (asPct ? pct(v, 1) : money(v, currency));
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `${title}: ${data.map((d) => `${d.label} ${fmt(d.v)}`).join(", ")}` });
  svg.append(s("line", { class: "base", x1: 0, x2: W, y1: y(0), y2: y(0) }));
  data.forEach((d, i) => {
    const x = i * step + (step - bw) / 2, y0 = y(Math.max(d.v, 0)), hgt = Math.max(Math.abs(y(d.v) - y(0)), 1.5);
    const tipText = `${d.label}: ${fmt(d.v)}`;
    const handlers = { mousemove: (e) => showTip(e, tipText), mouseleave: hideTip };
    svg.append(s("rect", { class: "hit", x: i * step, y: 0, width: step, height: H - bottom, on: handlers }),
      s("rect", { class: `b ${d.v < 0 ? "neg" : ""}`, x, y: y0, width: bw, height: hgt, rx: 3, on: handlers }),
      s("text", { class: "xl", x: i * step + step / 2, y: H - 4, "text-anchor": "middle", text: d.label.replace("FY", "’").replace(/^Q(\d) (\d\d)(\d\d)$/, "Q$1’$4") }));
  });
  const last = data[data.length - 1];
  return h("div", { class: "mini" }, h("h4", null, title, h("span", { text: `${last.label}: ${fmt(last.v)}` })), svg);
}

function historySection(stock) {
  const hist = stock.fundamental?.history;
  if (!hist || (!(hist.annual || []).length && !(hist.quarterly || []).length)) return null;
  const ccy = hist.currency;
  const host = h("div", { class: "stack" });
  const draw = (mode) => {
    const rows = (mode === "annual" ? hist.annual : hist.quarterly) || [];
    const withTtm = mode === "annual" && hist.ttm && hist.ttm.label === "TTM" ? [...rows, hist.ttm] : rows;
    const minis = [miniBars("Revenue", withTtm, "revenue", ccy), miniBars("Net income", withTtm, "net_income", ccy),
      miniBars("Free cash flow", withTtm, "free_cash_flow", ccy), miniBars("Operating margin", withTtm, "operating_margin", ccy, true),
      miniBars("Diluted EPS", rows.map((r) => ({ ...r })), "eps_diluted", ccy)].filter(Boolean)
      .map((el) => el);
    const cols = [["Revenue", "revenue", money], ["Gross profit", "gross_profit", money], ["Operating income", "operating_income", money], ["Net income", "net_income", money],
      ["Diluted EPS", "eps_diluted", (v, c) => price(v, c)], ["Operating cash flow", "operating_cash_flow", money], ["Free cash flow", "free_cash_flow", money],
      ["Gross margin", "gross_margin", (v) => pct(v)], ["Operating margin", "operating_margin", (v) => pct(v)], ["Net margin", "net_margin", (v) => pct(v)],
      ["Total debt", "total_debt", money], ["Cash", "cash", money], ["Equity", "equity", money]]
      .filter(([, key]) => withTtm.some((r) => isNum(r[key])));
    clear(host).append(minis.length ? h("div", { class: "minis" }, minis) : h("p", { class: "muted", text: "Not enough periods to chart." }),
      h("div", { class: "tablewrap" }, h("table", null,
        h("thead", null, h("tr", null, h("th", { scope: "col", text: `${ccy} · ${mode}` }), withTtm.map((r) => h("th", { scope: "col", class: "n", text: r.label })))),
        h("tbody", null, cols.map(([label, key, f]) => h("tr", null, h("th", { scope: "row", style: { "text-transform": "none", "letter-spacing": "0", "font-size": "13px", color: "var(--ink-2)", "font-weight": "500" }, text: label }), withTtm.map((r) => h("td", { class: "n", text: f(r[key], ccy) }))))))));
  };
  const btns = ["annual", "quarterly"].map((mode) => h("button", { type: "button", class: "btn small", "aria-pressed": String(mode === "annual"), text: mode === "annual" ? "Annual" : "Quarterly" }));
  btns.forEach((b, i) => b.addEventListener("click", () => { btns.forEach((o) => o.setAttribute("aria-pressed", String(o === b))); draw(i === 0 ? "annual" : "quarterly"); }));
  draw("annual");
  return h("section", { class: "card stack" }, h("div", { class: "spread" }, h("h2", { style: { margin: 0 }, text: `Financial history — reported in ${ccy}` }), h("div", { class: "row", role: "group", "aria-label": "Period" }, btns)),
    hist.ttm_basis ? h("p", { class: "small muted", text: `Latest column: ${hist.ttm_basis}.` }) : null, host);
}

// ---- valuation
function fairValueBar(fv) {
  const pts = [["Bear", fv.bear], ["Base", fv.base], ["Bull", fv.bull]].filter(([, v]) => isNum(v));
  if (pts.length < 2 || !isNum(fv.price)) return null;
  const all = [...pts.map((p) => p[1]), fv.price], lo = Math.min(...all), hi = Math.max(...all), pad = (hi - lo) * 0.08 || 1;
  const x = (v) => clamp(((v - (lo - pad)) / (hi - lo + 2 * pad)) * 100, 2, 98);
  return h("div", { class: "fvbar", role: "img", "aria-label": `Fair value: bear ${price(fv.bear, fv.currency)}, base ${price(fv.base, fv.currency)}, bull ${price(fv.bull, fv.currency)}; price ${price(fv.price, fv.currency)}` },
    h("div", { class: "track" }), h("div", { class: "band", style: { left: `${x(pts[0][1])}%`, width: `${Math.max(x(pts[pts.length - 1][1]) - x(pts[0][1]), 1)}%` } }),
    pts.map(([label, v]) => h("div", { class: "pt", style: { left: `${x(v)}%` } }, h("span", { text: `${label} ${price(v, fv.currency)}` }), h("i"))),
    h("div", { class: "pt price below", style: { left: `${x(fv.price)}%`, top: "auto", bottom: "0" } }, h("i", { style: { "margin-top": "0" } }), h("span", { text: `Price ${price(fv.price, fv.currency)}` })));
}

function valuationSection(stock) {
  const v = stock.valuation;
  if (!v) return null;
  const fv = v.fair_value, rd = v.reverse_dcf, cc = v.cost_of_capital, at = v.analyst_targets;
  const pctBar = (p) => (isNum(p) ? h("div", { class: "pctbar", title: `Cheaper than ${pct(1 - p, 0)} of the group` }, h("i", { style: { left: `${clamp(p, 0, 1) * 100}%` } })) : h("span", { class: "muted", text: DASH }));
  const fmtMult = (m, val) => (!isNum(val) ? DASH : /yield|spread/i.test(m.id) ? pct(val) : `${num(val, m.id === "peg" || m.id === "pb_vs_justified" ? 2 : 1)}x`);
  return h("section", { class: "card stack" },
    h("div", { class: "spread" }, h("h2", { style: { margin: 0 }, text: "Valuation" }),
      h("div", { class: "row" }, tag(text(v.label), scoreClass(v.score, 50), true), h("span", { class: "num", text: `score ${score(v.score)} · data ${pct(v.coverage, 0)}` }))),
    h("p", { text: text(v.summary) }),
    fv && fv.reliable === false ? h("div", { class: "notice s-mixed" }, h("b", { text: "Fair value is not reliable for this company. " }), text(fv.note)) : null,
    fv ? h("div", { class: "fv" }, fv.reliable === false ? null : fairValueBar(fv),
      h("div", { class: "row small" }, tag(`Upside to fair value ${pct(fv.upside_pct, 1, true)}`, isNum(fv.upside_pct) ? (fv.upside_pct >= 0.1 ? "s-strong" : fv.upside_pct <= -0.1 ? "s-weak" : "s-mixed") : "plain"),
        tag(`Margin of safety ${pct(fv.margin_of_safety, 1, true)}`), tag(`Model agreement: ${text(fv.confidence)}`)),
      fv.note ? h("p", { class: "small muted", text: fv.note }) : null) : h("div", { class: "notice", text: "No intrinsic-value model could run for this company, so there is no fair-value range." }),
    h("div", { class: "lenses" }, (v.lenses || []).map((l) => h("div", { class: "lens" }, h("div", { class: "t", text: text(l.name) }),
      h("div", { class: "row" }, h("span", { class: "num", style: { "font-weight": "700" }, text: score(l.score) }), h("div", { style: { flex: "1" } }, bar(l.score, { gate: 50 }))),
      h("div", { class: "small muted", text: `${text(l.summary)} Weight ${pct(l.weight, 0)}.` })))),
    (v.multiples || []).length ? h("div", null, h("h3", { class: "sub", text: "Multiples — against the industry, the analysed peers and its own history" }),
      h("div", { class: "tablewrap" }, h("table", null,
        h("thead", null, h("tr", null, ["Multiple", "Now", "Industry median", "Position in industry", "Peer median", "Own median", "Score", "Reading"].map((t, i) => h("th", { scope: "col", class: i >= 1 && i <= 6 && i !== 3 ? "n" : "", text: t })))),
        h("tbody", null, v.multiples.map((m) => h("tr", null,
          h("td", null, h("span", { text: text(m.name) }), m.formula ? h("span", { class: "why", text: m.formula }) : null),
          h("td", { class: "n", text: text(m.display) }), h("td", { class: "n", text: fmtMult(m, m.industry_median) }), h("td", null, pctBar(m.industry_percentile)),
          h("td", { class: "n", text: fmtMult(m, m.peer_median) }), h("td", { class: "n", text: fmtMult(m, m.history_median) }),
          h("td", { class: "n", text: isNum(m.score) ? score(m.score) : "n/a" }), h("td", null, text(m.interpretation || (m.reason ? `Not available — ${m.reason}` : DASH))))))))) : null,
    (v.models || []).length ? h("div", null, h("h3", { class: "sub", text: "Intrinsic-value models" }), v.models.map((m) => h("details", { class: `model ${m.applicable === false ? "off" : ""}` },
      h("summary", null, h("b", { text: text(m.name) }),
        m.applicable === false ? h("span", { class: "small", text: "did not run" }) : h("span", { class: "num", text: `${price(m.fair_value, fv?.currency || stock.company.currency)}  (${pct(m.upside_pct, 0, true)})` }),
        h("span", { class: "small muted", text: m.applicable === false ? "" : m.weight > 0 ? `weight ${pct(m.weight, 0)}` : "shown, not blended" })),
      h("div", { class: "body" }, m.applicable === false ? h("p", { class: "small", text: `Why: ${text(m.reason)}` }) : [
        isNum(m.low) && isNum(m.high) ? h("p", { class: "small muted", text: `Range ${price(m.low, stock.company.currency)} – ${price(m.high, stock.company.currency)}` }) : null,
        (m.inputs || []).length ? h("div", { class: "tablewrap" }, h("table", null, h("tbody", null, m.inputs.map((i) => h("tr", null, h("td", null, text(i.name), i.formula ? h("span", { class: "why", text: i.formula }) : null), h("td", { class: "n", text: text(i.display) })))))) : null,
        (m.notes || []).length ? h("ul", { class: "bullets small" }, m.notes.map((n) => h("li", { text: n }))) : null])))) : null,
    h("div", { class: "grid-3" },
      rd ? h("div", { class: "lens" }, h("div", { class: "t", text: "What the price already assumes" }), h("p", { class: "small", text: text(rd.interpretation) }), rd.assessment ? tag(`Expectations: ${rd.assessment}`, { undemanding: "s-strong", reasonable: "s-good", demanding: "s-mixed", extreme: "s-weak" }[rd.assessment] || "plain") : null) : null,
      cc ? h("div", { class: "lens" }, h("div", { class: "t", text: "Cost of capital" }), h("dl", { class: "facts", style: { "grid-template-columns": "1fr 1fr" } },
        fact("Risk-free", pct(cc.risk_free, 2)), fact("Equity premium", pct(cc.equity_risk_premium, 1)), fact("Beta used", num(cc.beta_used, 2)), fact("Cost of equity", pct(cc.cost_of_equity, 1)),
        fact("Cost of debt", pct(cc.cost_of_debt_pre_tax, 1)), fact("WACC", pct(cc.wacc, 1))), cc.risk_free_source ? h("div", { class: "small muted", text: cc.risk_free_source }) : null) : null,
      at ? h("div", { class: "lens" }, h("div", { class: "t", text: "Analyst targets (reference only)" }), h("dl", { class: "facts", style: { "grid-template-columns": "1fr 1fr" } },
        fact("Mean target", price(at.mean, at.currency)), fact("Upside", pct(at.upside_pct, 0, true)), fact("Low – high", `${price(at.low, at.currency)} – ${price(at.high, at.currency)}`), fact("Analysts", isNum(at.analysts) ? String(at.analysts) : DASH))) : null),
    (v.flags || []).length ? flagList(v.flags) : null,
    (v.notes || []).length ? h("ul", { class: "bullets small" }, v.notes.map((n) => h("li", { text: n }))) : null);
}

// ---- technicals
/** Buy zone / stop / targets of a plan that is not live: prices to watch, clearly not an order. */
function ladderBlock(plan) {
  const l = plan.ladder, ccy = plan.currency;
  if (!l || !isNum(l.buy) || !isNum(l.stop)) return null;
  return h("div", { class: "stack", style: { gap: "8px" } },
    h("h4", { class: "small", text: l.status === "pending" ? "Prices once the wait is over (not an order yet)" : "Prices to watch (reference only — not a buy signal)" }),
    l.note ? h("p", { class: "small muted", text: l.note }) : null,
    h("div", { class: "levels" },
      h("div", { class: "lvl entry" }, h("div", { class: "k", text: "Buy price" }), h("div", { class: "v", text: price(l.buy, ccy) }),
        h("div", { class: "d", text: isNum(l.buy_low) && isNum(l.buy_high) ? `Zone ${price(l.buy_low, ccy)} – ${price(l.buy_high, ccy)}` : "" }),
        isNum(plan.last_price) ? h("div", { class: "d", text: `${pct(l.buy / plan.last_price - 1, 1, true)} vs last ${price(plan.last_price, ccy)}` }) : null),
      h("div", { class: "lvl stop" }, h("div", { class: "k", text: "Stop-loss" }), h("div", { class: "v", text: price(l.stop, ccy) }), h("div", { class: "d", text: `${pct(l.stop_pct, 1)} below the buy price` })),
      (l.targets || []).map((t) => h("div", { class: "lvl tp" }, h("div", { class: "k", text: text(t.label) }), h("div", { class: "v", text: price(t.price, ccy) }),
        h("div", { class: "d", text: `${pct(t.gain_pct, 1, true)}${isNum(t.reward_risk) ? ` · ${num(t.reward_risk, 1)}R` : ""}` })))));
}

function planCard(plan) {
  const ccy = plan.currency;
  const r = plan.if_rises;
  const riseBlock = r ? h("div", { class: "notice s-good risebox" }, h("b", { text: "If the price goes up instead of dipping" }), h("span", { text: text(r.text) }),
    h("div", { class: "levels", style: { "margin-top": "10px" } },
      h("div", { class: "lvl entry" }, h("div", { class: "k", text: "Close above" }), h("div", { class: "v", text: price(r.trigger, ccy) }), h("div", { class: "d", text: `${pct(r.trigger_pct, 1, true)} vs last` })),
      h("div", { class: "lvl entry" }, h("div", { class: "k", text: "Then buy near" }), h("div", { class: "v", text: price(r.entry, ccy) }), isNum(r.shares) ? h("div", { class: "d", text: `${r.shares.toLocaleString("en-US")} shares` }) : null),
      h("div", { class: "lvl stop" }, h("div", { class: "k", text: "Stop-loss" }), h("div", { class: "v", text: price(r.stop, ccy) }), h("div", { class: "d", text: `${pct(r.stop_pct, 1)} risk per share` })),
      h("div", { class: "lvl tp" }, h("div", { class: "k", text: "First target" }), h("div", { class: "v", text: price(r.tp1, ccy) }), isNum(r.reward_risk) ? h("div", { class: "d", text: `${num(r.reward_risk, 1)}R` }) : null)),
    h("p", { class: "small muted", style: { "margin-top": "8px" }, text: text(r.why) })) : null;
  const list = (title, items) => ((items || []).length ? h("div", null, h("h4", { class: "small", style: { "margin-bottom": "4px" }, text: title }), h("ul", { class: "bullets small" }, items.map((x) => h("li", { text: x })))) : null);
  if (!plan.has_entry) {
    return h("div", { class: "plan wait s-mixed" },
      h("div", { class: "spread" }, h("div", { class: "action", text: text(plan.action_label) }), tag(text(plan.setup_label), "s-mixed", true)),
      h("p", { class: "small muted", text: plan.ladder ? "No order is justified yet. This is what has to happen first:" : "No entry, stop or targets are shown because none is justified yet. This is what has to happen first:" }),
      list("Triggers", plan.triggers), list("Why", plan.rationale), list("If it triggers", plan.management), list("Warnings", plan.warnings),
      ladderBlock(plan), riseBlock);
  }
  const p = plan.position;
  return h("div", { class: "plan" },
    h("div", { class: "spread" }, h("div", { class: "action", text: text(plan.action_label) }),
      h("div", { class: "row" }, tag(text(plan.setup_label), "plain"), isNum(plan.reward_risk) ? tag(`Reward : risk ${num(plan.reward_risk, 1)} : 1`, plan.reward_risk >= 2.5 ? "s-strong" : plan.reward_risk >= 1.5 ? "s-good" : "s-mixed", true) : null)),
    h("div", { class: "levels" },
      h("div", { class: "lvl entry" }, h("div", { class: "k", text: "Ideal entry" }), h("div", { class: "v", text: price(plan.entry, ccy) }),
        h("div", { class: "d", text: isNum(plan.entry_zone_low) && isNum(plan.entry_zone_high) ? `Buy zone ${price(plan.entry_zone_low, ccy)} – ${price(plan.entry_zone_high, ccy)}` : "" }),
        isNum(plan.last_price) && isNum(plan.entry) ? h("div", { class: "d", text: `${pct(plan.entry / plan.last_price - 1, 1, true)} vs last ${price(plan.last_price, ccy)}` }) : null),
      h("div", { class: "lvl stop" }, h("div", { class: "k", text: "Stop-loss" }), h("div", { class: "v", text: price(plan.stop, ccy) }), h("div", { class: "d", text: `${pct(plan.stop_pct, 1)} risk per share` })),
      (plan.targets || []).map((t) => h("div", { class: "lvl tp" }, h("div", { class: "k", text: text(t.label) }), h("div", { class: "v", text: price(t.price, ccy) }),
        h("div", { class: "d", text: `${pct(t.gain_pct, 1, true)} · ${num(t.reward_risk, 1)}R${isNum(t.sell_fraction) ? ` · sell ${Math.round(t.sell_fraction * 100)}%` : ""}` })))),
    h("div", { class: "grid-2" },
      h("div", { class: "stack", style: { gap: "8px" } },
        plan.entry_basis ? h("p", { class: "small" }, h("b", { text: "Entry: " }), plan.entry_basis) : null,
        plan.stop_basis ? h("p", { class: "small" }, h("b", { text: "Stop: " }), plan.stop_basis) : null,
        (plan.targets || []).filter((t) => t.basis).map((t) => h("p", { class: "small" }, h("b", { text: `${t.label}: ` }), t.basis)),
        plan.horizon ? h("p", { class: "small muted", text: plan.horizon }) : null),
      p ? h("div", { class: "lens" }, h("div", { class: "t", text: "Position size for your settings" }),
        h("dl", { class: "facts", style: { "grid-template-columns": "1fr 1fr" } }, fact("Shares", isNum(p.shares) ? p.shares.toLocaleString("en-US") : DASH), fact("Position value", money(p.position_value, ccy)),
          fact("Share of account", pct(p.position_pct, 1)), fact("Money at risk", money(p.risk_amount, ccy))),
        h("div", { class: "small muted", text: `Account ${money(p.account_size, ccy)}, ${pct(p.risk_pct, 2)} risk per trade${p.capped_by ? `; limited by ${p.capped_by}` : ""}.` }),
        (p.notes || []).map((n) => h("div", { class: "small muted", text: n }))) : null),
    riseBlock,
    h("div", { class: "grid-2" }, h("div", { class: "stack", style: { gap: "10px" } }, list("Why this plan", plan.rationale), list("Managing the trade", plan.management)),
      h("div", { class: "stack", style: { gap: "10px" } }, list("What cancels it", plan.invalidation), list("Warnings", plan.warnings))),
    (plan.evidence || []).length ? h("div", { class: "notice" }, h("b", { text: "How reliable is a plan like this? " }), plan.evidence.join(" ")) : null);
}

function technicalSection(stock, result) {
  const t = stock.technical, status = stock.technical_status;
  const f = stock.fundamental || {};
  const section = h("section", { class: "card stack" }, h("h2", { text: "Technical analysis & trade plan" }));
  if (status === "gated" || !t) {
    section.append(h("div", { class: "notice s-weak" }, h("b", { text: status === "unavailable" ? "Technical analysis unavailable. " : "No trade plan. " }),
      text(stock.technical_note || `Fundamental score ${isNum(f.score) ? f.score.toFixed(1) : DASH} is not above ${f.gate_threshold ?? 70}.`)));
  } else {
    if (status === "forced" && stock.technical_note) section.append(h("div", { class: "notice s-mixed", text: stock.technical_note }));
    section.append(h("div", { class: "row" }, tag(`Technical score ${score(t.score)} · ${text(t.label)}`, scoreClass(t.score, 60), true), tag(`Regime: ${text(t.regime_label)}`), t.weekly_trend ? tag(`Weekly trend: ${t.weekly_trend}`) : null),
      h("p", { text: text(t.summary) }));
    if (t.plan) section.append(planCard(t.plan));
    if ((t.flags || []).length) section.append(flagList(t.flags));
  }
  const chart = buildChart(stock);
  activeChart = chart;
  section.append(chart.element);
  if (t) {
    if ((t.components || []).length) section.append(h("div", null, h("h3", { class: "sub", text: "Technical score components" }), t.components.map((c) => pillarRow(c, 60))));
    if ((t.levels || []).length) {
      const ccy = stock.company.currency;
      section.append(h("div", null, h("h3", { class: "sub", text: "Support and resistance" }), h("div", { class: "tablewrap" }, h("table", null,
        h("thead", null, h("tr", null, ["Level", "Type", "Distance", "Strength", "What defines it"].map((x, i) => h("th", { scope: "col", class: i === 0 || i === 2 ? "n" : "", text: x })))),
        h("tbody", null, t.levels.map((l) => h("tr", null, h("td", { class: "n", text: price(l.price, ccy) }),
          h("td", null, tag(l.kind === "support" ? "Support" : "Resistance", l.kind === "support" ? "s-good" : "s-mixed", true)), h("td", { class: "n", text: pct(l.distance_pct, 1, true) }),
          h("td", null, h("div", { class: "scorecell", style: { "justify-content": "start" } }, h("span", { class: "num", text: score(l.strength) }), bar(l.strength, { gate: 60 }))), h("td", { text: text(l.label) }))))))));
    }
  }
  return section;
}

// ---- risk + news
function riskSection(stock) {
  const r = stock.risk || {};
  const safety = isNum(r.risk_score) ? 100 - r.risk_score : null;
  const news = (stock.news || []).filter((n) => n && n.title);
  return h("section", { class: "grid-2" },
    h("div", { class: "card stack" }, h("div", { class: "spread" }, h("h2", { style: { margin: 0 }, text: "Risk" }), tag(`${text(r.label)} risk · ${score(r.risk_score)}/100`, scoreClass(safety, 55), true)),
      h("p", { class: "small", text: text(r.summary) }),
      isNum(r.sizing_multiplier) && r.sizing_multiplier < 1 ? h("div", { class: "notice s-mixed", text: `Position sizes are cut to ${Math.round(r.sizing_multiplier * 100)}% because of this risk level.` }) : null,
      (r.flags || []).length ? flagList(r.flags) : null,
      h("div", { class: "tablewrap" }, metricsTable(r.metrics, 55)), h("p", { class: "small muted", text: "The score column shows safety (100 − risk points), so higher is still better." })),
    h("div", { class: "card stack news" }, h("h2", { text: "Recent headlines" }),
      news.length ? h("ul", { class: "plain" }, news.map((n) => { const url = safeUrl(n.url); return h("li", null, url ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer", text: n.title }) : h("span", { text: n.title }), h("div", { class: "small muted", text: [n.publisher, dateText(n.published)].filter((x) => x && x !== DASH).join(" · ") })); }))
        : h("p", { class: "muted", text: "No headlines available." })));
}

// ---- comparison, market, footer
function comparisonSection(result, { searched = true } = {}) {
  const cmp = result.comparison;
  if (!cmp || !(cmp.rows || []).length) return null;
  const symbols = cmp.symbols || [];
  const body = [];
  let group = null;
  cmp.rows.forEach((row) => {
    if (row.group !== group) { group = row.group; body.push(h("tr", { class: "group" }, h("td", { class: "sticky", colspan: String(symbols.length + 1), text: text(group) }))); }
    body.push(h("tr", null, h("th", { class: "sticky", scope: "row", style: { "text-transform": "none", "letter-spacing": "0", "font-size": "13px", color: "var(--ink)", "font-weight": "500" }, text: text(row.name) }),
      symbols.map((sym) => { const best = (row.best || []).includes(sym), worst = (row.worst || []).includes(sym);
        return h("td", { class: `n ${best ? "best" : worst ? "worst" : ""}` }, text(row.displays?.[sym]), best ? h("small", { text: "best" }) : worst ? h("small", { text: "worst" }) : null); })));
  });
  return h("section", { class: "card stack" }, h("h2", { text: "Side by side" }),
    h("div", { class: "tablewrap", style: { "max-height": "640px", overflow: "auto" } }, h("table", { class: "cmp" },
      h("thead", null, h("tr", null, h("th", { class: "sticky", scope: "col", text: "Metric" }), symbols.map((sym, i) => h("th", { scope: "col", class: "n", text: i === 0 && searched ? `${sym} (searched)` : sym })))),
      h("tbody", null, body))),
    (cmp.notes || []).map((n) => h("p", { class: "small muted", text: n })));
}

function marketSection(result) {
  const m = result.market;
  if (!m) return null;
  return h("section", { class: "card stack" }, h("div", { class: "spread" }, h("h2", { style: { margin: 0 }, text: "Market backdrop" }), tag(`Regime: ${text(m.regime_label)}`, toneClass(m.tone), true)),
    h("p", { text: text(m.summary) }),
    h("dl", { class: "facts" }, (m.benchmarks || []).map((b) => fact(text(b.name), `${text(b.trend)} · ${pct(b.return_3m, 1, true)} 3m`)),
      fact("VIX", `${num(m.vix, 1)}${m.vix_label ? ` (${m.vix_label})` : ""}`), fact("US 10-year", pct(m.risk_free_us, 2)), fact("Canada 10-year", pct(m.risk_free_ca, 2)), fact("USD/CAD", num(m.usdcad, 4))),
    (m.notes || []).length ? h("ul", { class: "bullets small" }, m.notes.map((n) => h("li", { text: n }))) : null);
}

function footerSection(result) {
  const t = result.timings || {};
  return h("footer", { class: "foot" }, h("div", { text: text(result.disclaimer) }),
    h("div", { text: `Scanned ${dateText(result.as_of)} ${result.as_of ? new Date(result.as_of).toLocaleTimeString() : ""}${isNum(t.total) ? ` · ${t.total.toFixed(1)} s` : ""}` }),
    (result.warnings || []).map((w) => h("div", { text: `Note: ${w}` })),
    h("div", null, "Data: Yahoo Finance and the Bank of Canada, cross-checked against SEC EDGAR filings. Charts: ", h("a", { href: "https://www.tradingview.com/", target: "_blank", rel: "noopener noreferrer", text: "TradingView Lightweight Charts" }), "."));
}

// ------------------------------------------------------------------------------------------ search box
const input = document.getElementById("search-input");
const list = document.getElementById("suggestions");
let suggestTimer = null, suggestSeq = 0, active = -1;

function closeSuggestions() { list.hidden = true; clear(list); active = -1; input.setAttribute("aria-expanded", "false"); }
function highlight(i) { active = i; [...list.children].forEach((li, n) => li.setAttribute("aria-selected", String(n === i))); }

async function loadSuggestions(q) {
  const seq = ++suggestSeq;
  try {
    const response = await fetch(`/api/search?${new URLSearchParams({ q })}`);
    const items = response.ok ? await response.json() : [];
    if (seq !== suggestSeq || document.activeElement !== input) return;
    clear(list);
    (Array.isArray(items) ? items : []).filter((x) => x && x.symbol).slice(0, 8).forEach((item) => {
      list.append(h("li", { role: "option", "aria-selected": "false", dataset: { symbol: item.symbol }, on: { mousedown: (e) => { e.preventDefault(); input.value = item.symbol; closeSuggestions(); go(item.symbol); } } },
        h("span", { class: "sym", text: item.symbol }), h("span", { text: text(item.name) }), h("span", { class: "ex", text: text(item.exchange) })));
    });
    list.hidden = !list.children.length;
    input.setAttribute("aria-expanded", String(!list.hidden));
    active = -1;
  } catch { closeSuggestions(); }
}

input.addEventListener("input", () => {
  clearTimeout(suggestTimer);
  const q = input.value.trim();
  if (q.length < 1) { closeSuggestions(); return; }
  suggestTimer = setTimeout(() => loadSuggestions(q), 180);
});
input.addEventListener("keydown", (e) => {
  const n = list.children.length;
  if (e.key === "ArrowDown" && n) { highlight((active + 1) % n); e.preventDefault(); }
  else if (e.key === "ArrowUp" && n) { highlight((active - 1 + n) % n); e.preventDefault(); }
  else if (e.key === "Escape") closeSuggestions();
});
input.addEventListener("blur", () => setTimeout(closeSuggestions, 120));
document.getElementById("search-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const picked = active >= 0 && list.children[active] ? list.children[active].dataset.symbol : null;
  const q = (picked || input.value).trim();
  clearTimeout(suggestTimer); suggestSeq += 1; closeSuggestions();
  if (q) { input.value = q; input.blur(); go(q); }
});
document.addEventListener("keydown", (e) => {
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName || "");
  if (e.key === "/" && !typing) { e.preventDefault(); input.focus(); input.select(); }
  if (e.key === "Escape" && !typing && stream) location.hash = "#/";
});

// ------------------------------------------------------------------------------------------ settings + theme
const pop = document.getElementById("settings-pop"), popBtn = document.getElementById("settings-btn");
const fAccount = document.getElementById("set-account"), fRisk = document.getElementById("set-risk");
function syncSettingsForm() { fAccount.value = settings.account; fRisk.value = settings.riskPct; }
function togglePop(open) { pop.hidden = !open; popBtn.setAttribute("aria-expanded", String(open)); if (open) fAccount.focus(); }
popBtn.addEventListener("click", () => togglePop(pop.hidden));
document.addEventListener("click", (e) => { if (!pop.hidden && !pop.contains(e.target) && !popBtn.contains(e.target)) togglePop(false); });
pop.addEventListener("keydown", (e) => { if (e.key === "Escape") { togglePop(false); popBtn.focus(); } });
function applySettings() {
  const account = Number(fAccount.value), risk = Number(fRisk.value);
  settings.account = Number.isFinite(account) && account >= 100 ? account : 100000;
  settings.riskPct = Number.isFinite(risk) && risk > 0 ? clamp(risk, 0.05, 10) : 1;
  store.set("nrscan.settings", settings);
  syncSettingsForm();
  if (location.hash.startsWith("#/scan/")) route();
}
[fAccount, fRisk].forEach((el) => el.addEventListener("change", applySettings));
syncSettingsForm();

document.getElementById("theme-btn").addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem("nrscan.theme", next); } catch { /* storage unavailable */ }
  if (current) showResult(current.result);       // charts read their colours at build time
});

window.addEventListener("hashchange", route);
route();
