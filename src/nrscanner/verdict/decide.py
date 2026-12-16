"""Comparison matrix, per-stock rating, ranking and the final verdict.

Ranking composite (0-100) = 50% fundamental score + 20% valuation + 20% technical readiness + 10% safety.
Only a company that clears the fundamental gate can be named the pick; if none does, the verdict says so
and shows the least-bad candidate as a watchlist name, not a recommendation.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Optional, Sequence

from nrscanner import fmt
from nrscanner.core import clamp
from nrscanner.facts import Facts
from nrscanner.models import (
    Comparison,
    ComparisonRow,
    FinalVerdict,
    MarketSummary,
    RankEntry,
    ScanSettings,
    StockAnalysis,
    StockVerdict,
)
from nrscanner.valuation.multiples import compute_multiples

W_FUNDAMENTAL, W_VALUATION, W_TECHNICAL, W_SAFETY = 0.50, 0.20, 0.20, 0.10
TECH_GATED, TECH_UNAVAILABLE, TECH_WAIT_FACTOR = 30.0, 40.0, 0.80
STRONG_FUNDAMENTAL, STRONG_VALUATION, STRONG_REWARD_RISK = 80.0, 50.0, 2.0

RATING_LABELS = {
    "strong_buy_candidate": "Strong buy candidate",
    "buy": "Buy — setup is live",
    "buy_on_pullback": "Buy on pullback",
    "buy_on_breakout": "Buy on breakout",
    "watchlist": "Watchlist — wait for a setup",
    "near_miss": "Watchlist — fundamentals just short",
    "neutral": "Neutral — no edge",
    "avoid": "Avoid",
    "unverified": "Data problem — do not act",
}
RATING_TONE = {"strong_buy_candidate": "positive", "buy": "positive", "buy_on_pullback": "positive",
               "buy_on_breakout": "positive", "watchlist": "neutral", "near_miss": "neutral", "neutral": "neutral",
               "avoid": "negative", "unverified": "negative"}


# ========================================================================================== comparison
def _fact(fid: str) -> Callable[[StockAnalysis, Facts, dict], tuple[Optional[float], str]]:
    def read(stock: StockAnalysis, facts: Facts, multiples: dict) -> tuple[Optional[float], str]:
        fact = facts.fact(fid)
        return fact.value, fact.display
    return read


def _multiple(mid: str, unit: str = "x") -> Callable[[StockAnalysis, Facts, dict], tuple[Optional[float], str]]:
    def read(stock: StockAnalysis, facts: Facts, multiples: dict) -> tuple[Optional[float], str]:
        value = multiples.get(mid)
        return value, fmt.by_unit(value, unit)
    return read


def _pillar(pid: str) -> Callable[[StockAnalysis, Facts, dict], tuple[Optional[float], str]]:
    def read(stock: StockAnalysis, facts: Facts, multiples: dict) -> tuple[Optional[float], str]:
        pillar = next((p for p in stock.fundamental.pillars if p.id == pid), None)
        value = pillar.score if pillar and pillar.sufficient else None
        return value, fmt.score(value)
    return read


def _attr(getter: Callable[[StockAnalysis], Optional[float]], formatter: Callable[[Any], str]
          ) -> Callable[[StockAnalysis, Facts, dict], tuple[Optional[float], str]]:
    def read(stock: StockAnalysis, facts: Facts, multiples: dict) -> tuple[Optional[float], str]:
        value = getter(stock)
        return value, formatter(value)
    return read


def _risk_metric(mid: str) -> Callable[[StockAnalysis, Facts, dict], tuple[Optional[float], str]]:
    def read(stock: StockAnalysis, facts: Facts, multiples: dict) -> tuple[Optional[float], str]:
        metric = next((m for m in stock.risk.metrics if m.id == mid), None)
        return (metric.value, metric.display) if metric else (None, fmt.DASH)
    return read


# (id, name, group, higher_is_better, reader). higher_is_better None = shown without best / worst.
ROWS: list[tuple[str, str, str, Optional[bool], Callable]] = [
    ("fundamental", "Fundamental score", "Scores", True, _attr(lambda s: s.fundamental.score, lambda v: f"{v:.1f}" if v is not None else fmt.DASH)),
    ("valuation_score", "Valuation score", "Scores", True, _attr(lambda s: s.valuation.score, fmt.score)),
    ("technical_score", "Technical score", "Scores", True, _attr(lambda s: s.technical.score if s.technical else None, fmt.score)),
    ("risk_score", "Risk score (lower is safer)", "Scores", False, _attr(lambda s: s.risk.risk_score, fmt.score)),
    ("p_profitability", "Profitability & returns", "Pillars", True, _pillar("profitability")),
    ("p_growth", "Growth", "Pillars", True, _pillar("growth")),
    ("p_health", "Financial health", "Pillars", True, _pillar("health")),
    ("p_quality", "Cash flow & earnings quality", "Pillars", True, _pillar("quality")),
    ("p_capital", "Capital allocation", "Pillars", True, _pillar("capital")),
    ("p_outlook", "Outlook & sentiment", "Pillars", True, _pillar("outlook")),
    ("upside", "Upside to fair value", "Valuation", True, _attr(lambda s: s.valuation.fair_value.upside_pct if s.valuation.fair_value else None, lambda v: fmt.pct(v, signed=True))),
    ("pe_fwd", "Forward P/E", "Valuation", False, _multiple("pe_fwd")),
    ("pe_ttm", "Trailing P/E", "Valuation", False, _multiple("pe_ttm")),
    ("peg", "PEG ratio", "Valuation", False, _multiple("peg")),
    ("ev_ebitda", "EV / EBITDA", "Valuation", False, _multiple("ev_ebitda")),
    ("pb", "Price / book", "Valuation", False, _multiple("pb")),
    ("ps", "Price / sales", "Valuation", False, _multiple("ps")),
    ("fcf_yield", "Free-cash-flow yield", "Valuation", True, _multiple("fcf_yield", "pct")),
    ("dividend_yield", "Dividend yield", "Valuation", True, _fact("dividend_yield")),
    ("roic", "Return on invested capital", "Profitability", True, _fact("roic")),
    ("roe", "Return on equity", "Profitability", True, _fact("roe")),
    ("gross_margin", "Gross margin", "Profitability", True, _fact("gross_margin")),
    ("operating_margin", "Operating margin", "Profitability", True, _fact("operating_margin")),
    ("net_margin", "Net margin", "Profitability", True, _fact("net_margin")),
    ("fcf_margin", "Free-cash-flow margin", "Profitability", True, _fact("fcf_margin")),
    ("revenue_growth_fy", "Revenue growth, last fiscal year", "Growth", True, _fact("revenue_growth_fy")),
    ("revenue_growth_q", "Revenue growth, latest quarter", "Growth", True, _fact("revenue_growth_q")),
    ("revenue_cagr", "Revenue growth, multi-year", "Growth", True, _fact("revenue_cagr")),
    ("revenue_growth_fwd", "Revenue growth expected", "Growth", True, _fact("revenue_growth_fwd")),
    ("eps_growth_fwd", "EPS growth expected", "Growth", True, _fact("eps_growth_fwd")),
    ("net_debt_to_ebitda", "Net debt / EBITDA", "Balance sheet", False, _fact("net_debt_to_ebitda")),
    ("interest_coverage", "Interest coverage", "Balance sheet", True, _fact("interest_coverage")),
    ("debt_to_equity", "Debt / equity", "Balance sheet", False, _fact("debt_to_equity")),
    ("equity_to_assets", "Equity / assets", "Balance sheet", True, _fact("equity_to_assets")),
    ("cash_conversion", "Cash conversion", "Quality", True, _fact("cash_conversion")),
    ("piotroski_f", "Piotroski F-score", "Quality", True, _fact("piotroski_f")),
    ("share_count_change", "Share count change (yearly)", "Capital allocation", False, _fact("share_count_change")),
    ("shareholder_yield", "Shareholder yield", "Capital allocation", True, _fact("shareholder_yield")),
    ("eps_revision_90d", "EPS estimate revision, 90 days", "Outlook", True, _fact("eps_revision_90d")),
    ("analyst_rating", "Analyst rating (1 = strong buy)", "Outlook", False, _fact("analyst_rating")),
    ("analyst_upside", "Analyst target upside", "Outlook", True, _fact("analyst_upside")),
    ("market_cap_usd", "Market cap (USD)", "Size & trading", None, _attr(lambda s: s.company.market_cap_usd, lambda v: fmt.money(v, "USD"))),
    ("volatility", "Volatility (annualised)", "Size & trading", False, _risk_metric("volatility")),
    ("max_drawdown", "Maximum drawdown, 3 years", "Size & trading", False, _risk_metric("max_drawdown")),
    ("beta", "Beta", "Size & trading", None, _risk_metric("beta")),
]


def compare(stocks: Sequence[StockAnalysis], facts_by_symbol: Mapping[str, Facts]) -> Comparison:
    symbols = [s.company.symbol for s in stocks]
    multiples = {symbol: compute_multiples(facts_by_symbol[symbol]) for symbol in symbols if symbol in facts_by_symbol}
    rows: list[ComparisonRow] = []
    for row_id, name, group, higher, reader in ROWS:
        values: dict[str, Optional[float]] = {}
        displays: dict[str, str] = {}
        for stock in stocks:
            symbol = stock.company.symbol
            facts = facts_by_symbol.get(symbol)
            if facts is None:
                values[symbol], displays[symbol] = None, fmt.DASH
                continue
            value, display = reader(stock, facts, multiples.get(symbol, {}))
            values[symbol], displays[symbol] = value, display
        known = {s: v for s, v in values.items() if v is not None}
        if not known:
            continue                                           # nobody has this number: leave the row out
        best: list[str] = []
        worst: list[str] = []
        if higher is not None and len(known) >= 2 and len(set(round(v, 6) for v in known.values())) > 1:
            top = max(known.values()) if higher else min(known.values())
            bottom = min(known.values()) if higher else max(known.values())
            best = [s for s, v in known.items() if abs(v - top) < 1e-9]
            worst = [s for s, v in known.items() if abs(v - bottom) < 1e-9]
        rows.append(ComparisonRow(id=row_id, name=name, group=group, higher_is_better=higher, values=values,
                                  displays=displays, best=best, worst=worst))
    notes = []
    currencies = {s.company.currency for s in stocks}
    if len(currencies) > 1:
        notes.append("Companies trade in different currencies (" + ", ".join(sorted(currencies)) + "): ratios are "
                     "comparable, share prices are not. Market caps are shown in US dollars.")
    templates = {s.fundamental.template_label for s in stocks}
    if len(templates) > 1:
        notes.append("These companies are scored on different templates (" + ", ".join(sorted(templates)) + "), so "
                     "some rows do not apply to all of them.")
    return Comparison(symbols=symbols, rows=rows, notes=notes)


# ============================================================================================ deciding
def technical_readiness(stock: StockAnalysis) -> float:
    technical = stock.technical
    if technical is None:
        return TECH_UNAVAILABLE if stock.technical_status == "unavailable" else TECH_GATED
    if not stock.fundamental.passed_gate:          # chart prices below the bar are information, not a ranking input
        return TECH_GATED
    score = technical.score if technical.score is not None else 50.0
    if technical.plan is None or not technical.plan.has_entry:
        return score * TECH_WAIT_FACTOR
    return score


def composite_of(stock: StockAnalysis) -> tuple[float, dict[str, Optional[float]]]:
    fundamental = stock.fundamental.score
    valuation = stock.valuation.score if stock.valuation.score is not None else 50.0
    technical = technical_readiness(stock)
    safety = 100.0 - stock.risk.risk_score if stock.risk.risk_score is not None else 50.0
    value = W_FUNDAMENTAL * fundamental + W_VALUATION * valuation + W_TECHNICAL * technical + W_SAFETY * safety
    return value, {"fundamental": fundamental, "valuation": stock.valuation.score,
                   "technical": stock.technical.score if stock.technical else None, "safety": safety}


def blocked(stock: StockAnalysis) -> bool:
    """True when the data behind the analysis failed a critical check: no buy answer may be given."""
    return bool(stock.trust and stock.trust.blocking)


def firmly_passed(stock: StockAnalysis) -> bool:
    """Passed the gate, and would still pass after an ordinary price move or a different weighting."""
    if not stock.fundamental.passed_gate:
        return False
    score_range = stock.trust.score_range if stock.trust else None
    return score_range is None or score_range.state == "clear_pass"


def _rate(stock: StockAnalysis) -> str:
    fundamental = stock.fundamental
    if blocked(stock):
        return "unverified"
    critical = any(flag.severity == "critical" for flag in fundamental.flags)
    if not fundamental.passed_gate:
        if fundamental.score >= fundamental.gate_threshold - 10 and not critical:
            return "near_miss"
        if fundamental.score >= 50 and not critical:
            return "neutral"
        return "avoid"
    plan = stock.technical.plan if stock.technical else None
    if plan is None or not plan.has_entry:
        return "watchlist"
    risky = stock.risk.label in ("High", "Extreme")
    strong = (fundamental.score >= STRONG_FUNDAMENTAL and (stock.valuation.score or 0.0) >= STRONG_VALUATION
              and (plan.reward_risk or 0.0) >= STRONG_REWARD_RISK and not risky and firmly_passed(stock))
    if strong:
        return "strong_buy_candidate"
    if plan.action == "buy_limit_pullback":
        return "buy_on_pullback"
    if plan.action == "buy_stop_breakout":
        return "buy_on_breakout"
    return "buy"


def _headline(stock: StockAnalysis, rating: str) -> str:
    company, fundamental, valuation = stock.company, stock.fundamental, stock.valuation
    plan = stock.technical.plan if stock.technical else None
    lead = f"{company.symbol} scores {fundamental.score:.0f}/100 ({fundamental.grade})"
    value = f", {valuation.label.lower()}" if valuation.score is not None else ""
    if rating == "unverified":
        return (f"{lead}, but the data failed a basic check, so the score cannot be relied on: "
                f"{(stock.trust.blocking_reason or '').split('. ')[0]}.")
    if not fundamental.passed_gate:
        return (f"{lead}{value} — not above the {fundamental.gate_threshold:.0f}-point bar, so not a buy; "
                "chart prices are shown for information.")
    if plan and plan.has_entry:
        first = plan.targets[0] if plan.targets else None
        return (f"{lead}{value}. {plan.action_label}: entry {fmt.price(plan.entry, plan.currency)}, stop "
                f"{fmt.price(plan.stop, plan.currency)}"
                + (f", TP1 {fmt.price(first.price, plan.currency)}" if first else "")
                + (f" ({plan.reward_risk:.1f}:1 reward to risk)." if plan.reward_risk else "."))
    if plan:
        trigger = plan.triggers[0] if plan.triggers else "a cleaner setup"
        return f"{lead}{value}. Fundamentals qualify, but the chart says wait: {trigger[0].lower() + trigger[1:]}"
    return f"{lead}{value}. Fundamentals qualify; technical analysis was unavailable."


def _final_headline(winner: StockAnalysis, is_target: bool, has_entry: bool) -> str:
    symbol = winner.company.symbol
    if has_entry:
        action = winner.verdict.rating_label.lower()
        return (f"{symbol} is the pick of its peer group — {action}" if is_target else f"Best pick: {symbol} — {action}")
    lead = f"{symbol} is the strongest of its peer group" if is_target else f"Strongest candidate: {symbol}"
    return f"{lead} — but there is no entry yet, wait for a setup"


def decide(stocks: Sequence[StockAnalysis], facts_by_symbol: Mapping[str, Facts], market: MarketSummary,
           settings: ScanSettings) -> FinalVerdict:
    scored = []
    for stock in stocks:
        composite, components = composite_of(stock)
        rating = _rate(stock)
        scored.append((stock, composite, components, rating))
    # Companies that clear the gate always rank above those that do not; unverifiable data ranks last.
    ordered = sorted(scored, key=lambda item: (blocked(item[0]), not item[0].fundamental.passed_gate, -item[1]))

    for rank, (stock, composite, components, rating) in enumerate(ordered, start=1):
        fundamental = stock.fundamental
        plan = stock.technical.plan if stock.technical else None
        reasons = list(fundamental.bull_case[:3])
        if plan and plan.rationale:
            reasons.extend(plan.rationale[:2])
        risks = list(fundamental.bear_case[:3]) + [flag.title for flag in stock.risk.flags
                                                   if flag.severity != "info"][:2]
        watch: list[str] = []
        if not fundamental.passed_gate:
            weakest = min((p for p in fundamental.pillars if p.sufficient and p.score is not None),
                          key=lambda p: p.score, default=None)
            watch.append(f"A fundamental score above {fundamental.gate_threshold:.0f} (now {fundamental.score:.1f})"
                         + (f"; the weakest pillar is {weakest.name.lower()} ({weakest.score:.0f})." if weakest else "."))
        if plan:
            watch.extend(plan.triggers[:2] if not plan.has_entry else plan.invalidation[:2])
        if stock.company.next_earnings_date:
            watch.append(f"Next earnings on {stock.company.next_earnings_date.isoformat()}.")
        conviction = clamp(composite * (0.6 + 0.4 * fundamental.confidence / 100.0), 0.0, 100.0)
        stock.verdict = StockVerdict(
            rating=rating, rating_label=RATING_LABELS[rating], tone=RATING_TONE[rating],
            conviction=round(conviction, 1), composite=round(composite, 1), rank=rank,
            headline=_headline(stock, rating), reasons=reasons[:5], risks=risks[:5], watch=watch[:4])

    ranking = [RankEntry(symbol=s.company.symbol, name=s.company.name, rank=s.verdict.rank or 0,
                         composite=round(c, 1), components={k: (None if v is None else round(v, 1)) for k, v in comp.items()},
                         rating=r, rating_label=RATING_LABELS[r], one_liner=s.verdict.headline,
                         is_target=s.company.is_target)
               for s, c, comp, r in ordered]

    target = next((s for s in stocks if s.company.is_target), stocks[0])
    qualifiers = [item for item in ordered if item[0].fundamental.passed_gate and not blocked(item[0])]
    caveats = []
    unverified = [s.company.symbol for s in stocks if blocked(s)]
    if unverified:
        caveats.append("The data for " + ", ".join(unverified) + " failed a basic check, so no answer is given for "
                       + ("it." if len(unverified) == 1 else "them."))
    narrow = [s.company.symbol for s in stocks if s.fundamental.passed_gate and not blocked(s) and not firmly_passed(s)]
    if narrow:
        caveats.append(", ".join(narrow) + (" passes" if len(narrow) == 1 else " pass") + " the bar only narrowly: an "
                       "ordinary price move could put the score back below it.")
    if market.regime in ("cautious", "risk_off"):
        caveats.append(market.summary)
    low_confidence = [s.company.symbol for s in stocks if s.fundamental.confidence < 60]
    if low_confidence:
        caveats.append("Data confidence is low for " + ", ".join(low_confidence) + ": treat those scores as provisional.")
    caveats.append("Scores are computed from Yahoo Finance data and consensus estimates; they are a research aid, "
                   "not a recommendation.")
    gate = settings.gate_threshold

    if not qualifiers:
        best = ordered[0][0]
        names = ", ".join(f"{s.company.symbol} {s.fundamental.score:.0f}" for s, *_ in ordered)
        withheld = [s.company.symbol for s in stocks if blocked(s) and s.fundamental.passed_gate]
        return FinalVerdict(
            winner=None, winner_name=None, winner_is_target=False, none_qualify=True,
            headline=(f"No pick: the data for {', '.join(withheld)} failed a basic check" if withheld else
                      f"None of the {len(stocks)} clears the {gate:.0f}-point fundamental bar"),
            narrative=((f"{', '.join(withheld)} scored above {gate:.0f}, but the figures behind the score failed a basic "
                        "check, so no answer is given. " if withheld else "")
                       + f"No company with reliable data scored above {gate:.0f} ({names}), so there is no trade plan to act on. "
                       f"The closest is {best.company.name} ({best.company.symbol}) at {best.fundamental.score:.1f}: "
                       f"{best.fundamental.summary}"),
            head_to_head=None, ranking=ranking,
            what_would_change=[w for s, *_ in ordered[:2] for w in s.verdict.watch[:1]],
            key_risks=list(best.fundamental.bear_case[:3]), caveats=caveats)

    winner = qualifiers[0][0]
    w_plan = winner.technical.plan if winner.technical else None
    w_fair = winner.valuation.fair_value
    parts = [f"{winner.company.name} ({winner.company.symbol}) ranks first with a fundamental score of "
             f"{winner.fundamental.score:.1f} ({winner.fundamental.grade})"]
    if winner.valuation.score is not None:
        parts[-1] += f" and a valuation that reads as {winner.valuation.label.lower()}"
        if w_fair and w_fair.upside_pct is not None and w_fair.reliable:
            parts[-1] += f" ({fmt.pct(w_fair.upside_pct, signed=True)} to a fair value of {fmt.price(w_fair.base, w_fair.currency)})"
    parts[-1] += "."
    if winner.fundamental.bull_case:
        parts.append(winner.fundamental.bull_case[0])
    if w_plan and w_plan.has_entry:
        first = w_plan.targets[0] if w_plan.targets else None
        parts.append(f"Technical plan — {w_plan.action_label.lower()}: entry {fmt.price(w_plan.entry, w_plan.currency)}, "
                     f"stop {fmt.price(w_plan.stop, w_plan.currency)}"
                     + (f", first target {fmt.price(first.price, w_plan.currency)}" if first else "") + ".")
    elif w_plan:
        parts.append("The chart does not offer an entry yet: " + (w_plan.triggers[0] if w_plan.triggers else "wait for a setup."))
    if len(qualifiers) > 1:
        others = ", ".join(f"{s.company.symbol} ({s.fundamental.score:.0f})" for s, *_ in qualifiers[1:])
        parts.append(f"Also above the bar: {others}.")
    failed = [s for s, *_ in ordered if not s.fundamental.passed_gate and not blocked(s)]
    if failed:
        parts.append("Below the bar: " + ", ".join(f"{s.company.symbol} ({s.fundamental.score:.0f})" for s in failed) + ".")

    head_to_head = None
    if winner is not target:
        t, w = target, winner
        bits = [f"fundamental score {w.fundamental.score:.0f} vs {t.fundamental.score:.0f}"]
        if w.valuation.score is not None and t.valuation.score is not None:
            bits.append(f"valuation {w.valuation.label.lower()} vs {t.valuation.label.lower()}")
        w_pillars = {p.id: p for p in w.fundamental.pillars if p.sufficient and p.score is not None}
        t_pillars = {p.id: p for p in t.fundamental.pillars if p.sufficient and p.score is not None}
        gaps = sorted(((w_pillars[k].score - t_pillars[k].score, k) for k in w_pillars.keys() & t_pillars.keys()), reverse=True)
        if gaps and gaps[0][0] > 5:
            bits.append(f"stronger {w_pillars[gaps[0][1]].name.lower()} ({w_pillars[gaps[0][1]].score:.0f} vs {t_pillars[gaps[0][1]].score:.0f})")
        if gaps and gaps[-1][0] < -5:
            bits.append(f"though {t.company.symbol} is better on {t_pillars[gaps[-1][1]].name.lower()} "
                        f"({t_pillars[gaps[-1][1]].score:.0f} vs {w_pillars[gaps[-1][1]].score:.0f})")
        verdict_on_target = ("it also clears the bar" if t.fundamental.passed_gate
                             else f"it does not clear the {gate:.0f}-point bar")
        head_to_head = (f"You searched {t.company.symbol}; {w.company.symbol} is the better candidate: "
                        + "; ".join(bits) + f". As for {t.company.symbol}, {verdict_on_target}.")

    change = list(winner.verdict.watch[:2])
    if len(qualifiers) > 1:
        runner = qualifiers[1][0]
        change.append(f"{runner.company.symbol} would take the lead if its composite ({qualifiers[1][1]:.0f}) overtook "
                      f"{winner.company.symbol}'s ({qualifiers[0][1]:.0f}) — for example on a better entry or valuation.")
    return FinalVerdict(
        winner=winner.company.symbol, winner_name=winner.company.name, winner_is_target=winner is target,
        none_qualify=False,
        headline=_final_headline(winner, winner is target, bool(w_plan and w_plan.has_entry)),
        narrative=" ".join(parts), head_to_head=head_to_head, ranking=ranking, what_would_change=change[:4],
        key_risks=(list(winner.fundamental.bear_case[:3]) + [f.title for f in winner.risk.flags if f.severity != "info"])[:5],
        caveats=caveats)
