// Compare page: two to five companies you chose, side by side, and "which one should I choose?". Every figure
// and sentence comes from the server (a ScanResult with .choice); this file only lays it out.
import { DASH, h, isNum, price, ring, tag, text, toneClass } from "./util.js";

const KEY = "nrscan.compare";
export const MAX_COMPARE = 5;

function read() {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) || "[]");
    return Array.isArray(v) ? v.filter((x) => typeof x === "string" && x).slice(0, MAX_COMPARE) : [];
  } catch { return []; }
}
function write(list) { try { localStorage.setItem(KEY, JSON.stringify(list.slice(0, MAX_COMPARE))); } catch { /* private mode */ } }

/** The companies waiting to be compared, kept in this browser. */
export const compareList = {
  get: read,
  set: (list) => write([...new Set(list.map((x) => x.trim().toUpperCase()).filter(Boolean))]),
  add(symbol) {
    const sym = symbol.trim().toUpperCase(), list = read();
    if (sym && !list.includes(sym) && list.length < MAX_COMPARE) write([...list, sym]);
    return read();
  },
  remove(symbol) { write(read().filter((x) => x !== symbol)); return read(); },
};
export const compareHash = (list) => `#/compare/${list.map((x) => encodeURIComponent(x)).join(",")}`;

/** "Add to comparison" on a company's report; once added it leads to the Compare page. */
export function compareButton(symbol) {
  const sym = symbol.toUpperCase();
  const btn = h("button", { type: "button", class: "btn small" });
  const paint = () => {
    const list = read(), inList = list.includes(sym);
    btn.textContent = !inList ? "⇄ Add to comparison" : list.length >= 2 ? `⇄ Compare ${list.length} now` : "⇄ In comparison: add another";
    btn.title = inList ? `Compare ${list.join(", ")}` : `Put ${sym} side by side with other companies`;
    btn.dataset.in = inList ? "1" : "";
  };
  paint();
  btn.addEventListener("click", () => {
    const list = read();
    if (btn.dataset.in || list.length >= MAX_COMPARE) { location.hash = list.length >= 2 ? compareHash(list) : "#/compare"; return; }
    compareList.add(sym);
    paint();
  });
  return btn;
}

// ------------------------------------------------------------------------------------------ choosing the companies
/** The list of companies and the box to add more. ``onChange`` repaints; ``onRun`` starts the comparison. */
export function builderCard(list, { onChange, onRun }) {
  const input = h("input", { type: "text", class: "input", placeholder: "Ticker or company, e.g. TSM", "aria-label": "Add a company to compare",
    autocomplete: "off", spellcheck: "false", style: { "min-width": "220px", flex: "1" } });
  const add = () => { const v = input.value.trim(); if (v) onChange(compareList.add(v)); };
  const full = list.length >= MAX_COMPARE;
  return h("section", { class: "card stack" },
    h("h1", { class: "page-h", text: "Compare companies" }),
    h("p", { class: "lead", text: "Put two to five companies side by side. Each gets the same checks as a full report: the business, the price, the chart and the entry price, and the risk. Then ask which one to choose." }),
    h("div", { class: "row cmp-chips" }, list.length ? list.map((sym) => h("span", { class: "cmp-chip" }, h("b", { class: "num", text: sym }),
      h("button", { type: "button", class: "x", "aria-label": `Remove ${sym}`, title: `Remove ${sym}`, text: "×", on: { click: () => onChange(compareList.remove(sym)) } })))
      : h("span", { class: "muted", text: "No companies yet. Add two or more." })),
    h("form", { class: "row", on: { submit: (e) => { e.preventDefault(); add(); } } }, input,
      h("button", { type: "submit", class: "btn", text: full ? `${MAX_COMPARE} is the most` : "Add", disabled: full })),
    h("div", { class: "row" },
      h("button", { type: "button", class: "btn primary", text: list.length >= 2 ? `Compare ${list.join(" vs ")}` : "Add at least two companies",
        disabled: list.length < 2, on: { click: () => onRun(list) } }),
      list.length ? h("button", { type: "button", class: "btn small", text: "Clear the list", on: { click: () => { write([]); onChange([]); } } }) : null),
    h("p", { class: "small muted", text: "Tip: on any company's report, press “⇄ Add to comparison”. A comparison takes 10–30 seconds the first time; repeats within 15 minutes are instant." }));
}

// ------------------------------------------------------------------------------------------ the answer
const CONFIDENCE = { clear: ["A clear choice", "s-strong"], close: ["A close call", "s-mixed"], neither: ["Neither passes our quality bar", "s-weak"] };

function choiceCard(c) {
  const [label, tone] = CONFIDENCE[c.confidence] || CONFIDENCE.neither;
  const who = c.pick || c.lean;
  return h("section", { class: `card stack verdict answer ${tone}`, id: "cmp-answer", "aria-labelledby": "cmp-answer-h" },
    h("div", { class: "section-title", style: { margin: 0 }, text: "Which one should you choose?" }),
    h("h1", { id: "cmp-answer-h", text: text(c.headline) }),
    h("div", { class: "row" }, tag(label, tone, true)),
    c.summary ? h("p", { text: c.summary }) : null,
    c.buy_note ? h("div", { class: "notice s-none" }, h("b", { text: c.pick ? `If you buy ${c.pick}` : who ? `If you still want ${who}` : "What to do" }), h("div", { text: c.buy_note })) : null,
    (c.against || []).length ? h("div", null, h("h3", { class: "sub", text: `What speaks against ${who}` }), h("ul", { class: "bullets" }, c.against.map((x) => h("li", { text: x })))) : null,
    (c.caveats || []).length ? h("ul", { class: "bullets small muted" }, c.caveats.map((x) => h("li", { text: x }))) : null);
}

const ENTRY_TONE = { buy: "s-strong", wait: "s-mixed", below_bar: "s-weak", none: "s-none" };
const ENTRY_WORD = { buy: "Buy plan", wait: "Chart says wait", below_bar: "Below the quality bar", none: "No price" };

function companyCard(stock, go) {
  const c = stock.company, f = stock.fundamental, v = stock.verdict || {}, e = stock.entry;
  return h("div", { class: "cmp-card" },
    h("div", { class: "row", style: { "justify-content": "space-between", "align-items": "flex-start" } },
      h("div", null, h("button", { type: "button", class: "linklike sym", text: c.symbol, title: `Open the full report on ${c.symbol}`, on: { click: () => go(c.symbol) } }),
        h("div", { class: "small muted", text: text(c.name) }),
        h("div", { class: "num", text: isNum(c.price) ? price(c.price, c.currency) : DASH })),
      ring(f.score, { size: 58, gate: f.gate_threshold, label: `${c.symbol} score` })),
    h("div", { class: "row", style: { gap: "6px" } }, tag(text(v.rating_label), toneClass(v.tone), true), f.grade ? tag(`Grade ${f.grade}`) : null),
    e ? h("div", { class: `cmp-entry ${ENTRY_TONE[e.state] || "s-none"}` },
      h("div", { class: "k", text: ENTRY_WORD[e.state] || "Entry" }), h("div", { class: "v", text: text(e.headline) }),
      (e.rows || []).slice(0, 3).map((r) => h("div", { class: "small" }, h("span", { class: "muted", text: `${r.label}: ` }), h("b", { class: "num", text: r.price })))) : null,
    h("button", { type: "button", class: "btn small", text: "Open the full report", on: { click: () => go(c.symbol) } }));
}

function headToHead(c, symbols) {
  if (!c || !(c.rows || []).length) return null;
  return h("section", { class: "card stack" }, h("h2", { text: "Question by question" }),
    h("div", { class: "tablewrap" }, h("table", { class: "h2h" },
      h("thead", null, h("tr", null, h("th", { scope: "col", text: "Question" }), symbols.map((sym) => h("th", { scope: "col", text: sym })))),
      h("tbody", null, c.rows.map((row) => h("tr", null,
        h("th", { scope: "row" }, h("span", { class: "q", text: row.question }), h("span", { class: "why", text: row.text })),
        symbols.map((sym) => {
          const win = row.winner === sym;
          return h("td", { class: win ? "win" : "" }, win ? h("span", { class: "mark", "aria-label": "ahead", text: row.margin === "slight" ? "✓ slightly" : "✓" }) : null,
            h("span", { text: text(row.values?.[sym]) || DASH }));
        })))))),
    h("p", { class: "small muted", text: "✓ marks the company ahead on that question. No mark: too close to call, or not enough data." }));
}

/** The whole result: the companies, the button that reveals the answer, the questions, then every number. */
export function compareResult(result, { go, table, change }) {
  const stocks = [result.target, ...(result.peers || [])].filter(Boolean);
  const symbols = stocks.map((s) => s.company.symbol);
  const c = result.choice;
  const answer = c ? h("div", { hidden: true }, choiceCard(c)) : null;
  const ask = c ? h("button", { type: "button", class: "btn primary big", text: "Which one should I choose?",
    on: { click: () => { answer.hidden = false; ask.remove(); answer.scrollIntoView({ behavior: "smooth", block: "start" }); } } }) : null;
  return [
    h("section", { class: "card stack" },
      h("div", { class: "spread" }, h("h1", { class: "page-h", style: { margin: 0 }, text: symbols.join(" vs ") }),
        h("button", { type: "button", class: "btn small", text: "Change the companies", on: { click: change } })),
      h("p", { class: "small muted", text: `The same checks on each company, as of ${new Date(result.as_of).toLocaleString()}. Scores are out of 100; the pass mark is ${stocks[0]?.fundamental?.gate_threshold ?? 70}.` }),
      (result.warnings || []).length ? h("div", { class: "notice s-mixed" }, result.warnings.map((w) => h("div", { text: w }))) : null,
      h("div", { class: "cmp-grid" }, stocks.map((s) => companyCard(s, go))),
      ask),
    answer,
    headToHead(c, symbols),
    table ? h("details", { class: "card cmp-more" }, h("summary", { class: "section-title", style: { cursor: "pointer", margin: 0 }, text: "Every number side by side" }), table()) : null,
    h("footer", { class: "foot" }, h("div", { text: text(result.disclaimer) })),
  ].filter(Boolean);
}
