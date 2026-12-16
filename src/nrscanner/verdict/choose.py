"""Which one should I choose? The answer for companies you chose to compare yourself.

The pick follows the verdict's own ranking (companies above the quality bar first, then the composite of
business, price, chart and risk), so the comparison and the full report never disagree. What this adds is
the reasoning laid out one question at a time, how close the call is, what to do about the pick today, and
what speaks against it. Every sentence is built from numbers already in the scan: nothing new is estimated.
"""

from __future__ import annotations

from datetime import date
from typing import Callable, Optional, Sequence

from nrscanner import fmt
from nrscanner.models import Choice, ChoiceRow, FinalVerdict, StockAnalysis
from nrscanner.verdict.decide import TECH_WAIT_FACTOR, blocked

CLOSE_COMPOSITE = 4.0          # composite points between the first two that make it a close call
EARNINGS_DAYS = 14             # results this close are worth a warning

PRICE_WORDS = {"Deeply undervalued": "cheap", "Undervalued": "cheap", "Fairly valued": "about fair",
               "Fully valued": "a bit pricey", "Expensive": "expensive", "Very expensive": "very expensive"}
PILLARS = (
    ("growth", "Which is growing faster?", "growth"),
    ("profitability", "Which makes more money from its sales?", "profitability"),
    ("health", "Which is financially safer?", "financial safety"),
    ("quality", "Whose profits are more real cash?", "cash quality"),
)


def _symbol(stock: StockAnalysis) -> str:
    return stock.company.symbol


def _pillar(stock: StockAnalysis, pillar_id: str) -> Optional[float]:
    for pillar in stock.fundamental.pillars:
        if pillar.id == pillar_id and pillar.sufficient and pillar.score is not None:
            return float(pillar.score)
    return None


def _row(question: str, short: str, stocks: Sequence[StockAnalysis], value: Callable[[StockAnalysis], Optional[float]],
         show: Callable[[StockAnalysis], str], say: Callable[[StockAnalysis, StockAnalysis, str], str], *,
         higher_better: bool = True, clear: float = 5.0, slight: float = 2.0) -> tuple[ChoiceRow, str]:
    """One question: the leader, by how much, a sentence with the numbers, and what each company shows."""
    values = {_symbol(s): show(s) for s in stocks}
    known = [(s, value(s)) for s in stocks if value(s) is not None]
    if len(known) < 2:
        return ChoiceRow(question=question, margin="none", values=values,
                         text="Not enough data to compare on this."), short
    known.sort(key=lambda item: item[1], reverse=higher_better)
    (best, a), (second, b) = known[0], known[1]
    gap = abs(a - b)
    margin = "clear" if gap >= clear else "slight" if gap >= slight else "tie"
    return ChoiceRow(question=question, winner=None if margin == "tie" else _symbol(best), margin=margin,
                     text=say(best, second, margin), values=values), short


def _rows(stocks: Sequence[StockAnalysis]) -> list[tuple[ChoiceRow, str]]:
    rows = []

    def business(a, b, margin):
        fa, fb = a.fundamental.score, b.fundamental.score
        if margin == "tie":
            return f"About level: {_symbol(a)} scores {fa:.0f} out of 100 and {_symbol(b)} {fb:.0f}."
        lead = "clearly the stronger business" if margin == "clear" else "slightly ahead"
        return f"{_symbol(a)} scores {fa:.0f} out of 100 against {_symbol(b)}'s {fb:.0f}: {lead} on our checks."

    rows.append(_row("Which is the better business?", "business quality", stocks, lambda s: s.fundamental.score,
                     lambda s: f"{s.fundamental.score:.0f}/100 ({s.fundamental.grade})", business))

    def price_show(s: StockAnalysis) -> str:
        words = PRICE_WORDS.get(s.valuation.label, s.valuation.label.lower())
        fair = s.valuation.fair_value
        if fair and fair.reliable and fair.upside_pct is not None:
            return f"Looks {words} · fair value {fmt.pct(fair.upside_pct, 0, signed=True)}"
        return f"Looks {words}"

    def price(a, b, margin):
        wa = PRICE_WORDS.get(a.valuation.label, a.valuation.label.lower())
        wb = PRICE_WORDS.get(b.valuation.label, b.valuation.label.lower())
        fa, fb = a.valuation.fair_value, b.valuation.fair_value
        gaps = (f" (our fair value is {fmt.pct(fa.upside_pct, 0, signed=True)} away for {_symbol(a)}, "
                f"{fmt.pct(fb.upside_pct, 0, signed=True)} for {_symbol(b)})"
                if fa and fb and fa.reliable and fb.reliable and fa.upside_pct is not None and fb.upside_pct is not None else "")
        if margin == "tie":
            return f"Priced about the same on our checks: {_symbol(a)} looks {wa}, {_symbol(b)} {wb}{gaps}."
        if wa == wb:
            return f"Both look {wa}, {_symbol(a)} more so{gaps}: it gives more for the money."
        return f"{_symbol(a)} looks {wa} and {_symbol(b)} {wb}{gaps}, so {_symbol(a)} gives more for the money."

    rows.append(_row("Which is better priced?", "price", stocks, lambda s: s.valuation.score, price_show, price,
                     clear=8.0, slight=3.0))

    for pillar_id, question, short in PILLARS:
        def say(a, b, margin, pid=pillar_id, words=short):
            pa, pb = _pillar(a, pid), _pillar(b, pid)
            if margin == "tie":
                return f"About level on {words}: {pa:.0f} and {pb:.0f} out of 100."
            return f"{_symbol(a)} {pa:.0f} out of 100 on {words}, {_symbol(b)} {pb:.0f}."

        rows.append(_row(question, short, stocks, lambda s, pid=pillar_id: _pillar(s, pid),
                         lambda s, pid=pillar_id: "n/a" if _pillar(s, pid) is None else f"{_pillar(s, pid):.0f}/100",
                         say, clear=8.0, slight=3.0))

    def chart_value(s: StockAnalysis) -> Optional[float]:
        t = s.technical
        if t is None or t.score is None:
            return None
        return float(t.score) * (1.0 if t.plan and t.plan.has_entry else TECH_WAIT_FACTOR)

    def chart_show(s: StockAnalysis) -> str:
        t = s.technical
        if t is None or t.score is None:
            return "n/a"
        state = "a buy plan" if t.plan and t.plan.has_entry else "says wait"
        return f"{t.score:.0f}/100 · {state}"

    def chart(a, b, margin):
        ta, tb = a.technical, b.technical
        buy = lambda s: bool(s.technical.plan and s.technical.plan.has_entry)  # noqa: E731
        scores = f"{ta.score:.0f} against {tb.score:.0f} out of 100"
        if buy(a) and not buy(b):
            return f"{_symbol(a)}'s chart offers a buy plan today; {_symbol(b)}'s says wait ({scores})."
        if buy(a) and buy(b):
            lead = "Both charts offer a buy plan" + ("." if margin == "tie" else f"; {_symbol(a)}'s is the stronger")
            return f"{lead} ({scores})."
        if margin == "tie":
            return f"Neither chart offers a buy today, and they are in similar shape ({scores})."
        return f"Neither chart offers a buy today. {_symbol(a)}'s is in better shape ({scores})."

    rows.append(_row("Which has the better chart right now?", "the chart", stocks, chart_value, chart_show, chart,
                     clear=8.0, slight=3.0))

    def risk(a, b, margin):
        if margin == "tie":
            return f"About as risky as each other: {a.risk.label.lower()} and {b.risk.label.lower()}."
        return (f"{_symbol(a)} is the less risky share ({a.risk.label.lower()} risk) against {_symbol(b)} "
                f"({b.risk.label.lower()} risk): smaller price swings and falls.")

    rows.append(_row("Which is less risky to hold?", "lower risk", stocks, lambda s: s.risk.risk_score,
                     lambda s: s.risk.label, risk, higher_better=False, clear=8.0, slight=3.0))

    def analysts_value(s: StockAnalysis) -> Optional[float]:
        at = s.valuation.analyst_targets
        return None if at is None or at.upside_pct is None else float(at.upside_pct) * 100.0

    def analysts_show(s: StockAnalysis) -> str:
        at = s.valuation.analyst_targets
        if at is None or at.upside_pct is None:
            return "n/a"
        return f"{fmt.pct(at.upside_pct, 0, signed=True)} to the average target"

    def analysts(a, b, margin):
        ua, ub = a.valuation.analyst_targets.upside_pct, b.valuation.analyst_targets.upside_pct
        lead = "About the same room" if margin == "tie" else f"{_symbol(a)} has more room"
        return (f"{lead} to analysts' average targets: {fmt.pct(ua, 0, signed=True)} for {_symbol(a)}, "
                f"{fmt.pct(ub, 0, signed=True)} for {_symbol(b)}. Their targets tend to run optimistic.")

    rows.append(_row("What do analysts expect?", "analyst targets", stocks, analysts_value, analysts_show, analysts,
                     clear=10.0, slight=4.0))
    return rows


def _weak_points(stock: StockAnalysis, limit: int = 2) -> list[str]:
    """The company's own weak spots in plain words: its weakest report-card answers, then serious warnings."""
    from nrscanner.report.plain import _report_card            # the beginner wording of the same scores
    card = sorted((r for r in _report_card(stock) if r.tone == "negative"), key=lambda r: r.score or 0.0)
    out = [r.explanation for r in card]
    out += [f"{flag.title}. {flag.message}" for flag in stock.fundamental.flags if flag.severity in ("critical", "warning")]
    if stock.risk.label in ("High", "Extreme"):
        out.append("The share price swings a lot, so expect big moves up and down.")
    return [" ".join(item.replace("..", ".").split()) for item in out][:limit]


def _join(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def choose(stocks: Sequence[StockAnalysis], final: FinalVerdict, today: Optional[date] = None) -> Choice:
    """The answer to "which one should I choose?". Call after ``decide`` (it reads each stock's verdict)."""
    today = today or date.today()
    ranked = sorted(stocks, key=lambda s: s.verdict.rank or 99)
    usable = [s for s in ranked if not blocked(s)]
    pairs = _rows(stocks)
    rows = [row for row, _ in pairs]
    shorts = {row.question: short for row, short in pairs}
    winner = next((s for s in usable if s.fundamental.passed_gate), None)
    runner = next((s for s in usable if s is not winner), None)
    gate = stocks[0].fundamental.gate_threshold if stocks else 70.0

    caveats = ["This is the scanner's reading of the numbers, not a forecast. Whether its scores pick shares "
               "that beat the market has not been proven yet: the Track record page keeps count."]
    for s in stocks:
        if blocked(s):
            caveats.append(f"The data for {_symbol(s)} failed a basic check, so it cannot be picked.")
        elif s.trust is not None and s.trust.level == "low":
            caveats.append(f"The data for {_symbol(s)} is less reliable than usual: treat its numbers with care.")

    def ahead_on(stock: StockAnalysis) -> list[str]:
        return [shorts[r.question] for r in rows if r.winner == _symbol(stock)]

    if winner is None:
        lean = usable[0] if usable else None
        choice = Choice(confidence="neither", caveats=caveats, rows=rows,
                        headline=f"Neither passes our quality bar of {gate:.0f}")
        if lean is not None:
            others = [s for s in usable if s is not lean]
            choice.lean = _symbol(lean)
            choice.headline += f" — {_symbol(lean)} is the stronger" + (" of the two" if len(stocks) == 2 else "")
            scores = _join([f"{_symbol(s)} {s.fundamental.score:.0f}" for s in usable])
            choice.summary = (f"None of them scores above {gate:.0f} ({scores}), so the scanner would buy none of "
                              f"them today. If you must choose, {_symbol(lean)} ranks first"
                              + (f": it is ahead on {_join(ahead_on(lean))}." if ahead_on(lean) else ".")
                              + (f" {_join([_symbol(s) for s in others])} is ahead on "
                                 f"{_join(ahead_on(others[0]))}." if others and ahead_on(others[0]) else ""))
            if lean.entry is not None:
                choice.buy_note = f"{lean.entry.headline}. {lean.entry.status}"
            choice.against = [r.text for r in rows if r.winner and r.winner != _symbol(lean)][:3] + _weak_points(lean)
        else:
            choice.summary = "The data for every company failed a basic check, so no answer can be given."
        return choice

    wins, others = ahead_on(winner), [s for s in usable if s is not winner]
    close = bool(runner is not None and runner.fundamental.passed_gate and winner.verdict.composite is not None
                 and runner.verdict.composite is not None
                 and abs(winner.verdict.composite - runner.verdict.composite) < CLOSE_COMPOSITE)
    choice = Choice(pick=_symbol(winner), pick_name=winner.company.name, confidence="close" if close else "clear",
                    rows=rows, caveats=caveats)
    names = _join([_symbol(s) for s in others])
    if close:
        choice.headline = f"{_symbol(winner)}, by a small margin over {_symbol(runner)}"
    else:
        choice.headline = f"Choose {_symbol(winner)}" + (f" over {names}" if names else "")
    parts = []
    if wins:
        parts.append(f"{_symbol(winner)} is ahead on {_join(wins)}.")
    for other in others:
        theirs = ahead_on(other)
        if theirs:
            parts.append(f"{_symbol(other)} is ahead on {_join(theirs)}.")
    below = [s for s in others if not s.fundamental.passed_gate]
    if below:
        parts.append(_join([f"{_symbol(s)} scores {s.fundamental.score:.0f}" for s in below])
                     + f", below our pass mark of {gate:.0f}, so " + ("it is" if len(below) == 1 else "they are")
                     + " not a buy on our checks.")
    if close:
        parts.append(f"Both pass, and the overall scores are within a few points: either is a defensible choice. "
                     f"{_symbol(winner)} edges it on the overall score, which weighs the business most.")
    elif winner.trust and winner.trust.score_range and winner.trust.score_range.state == "borderline_pass":
        parts.append(f"{_symbol(winner)} only just passes the quality bar, so keep the amount small.")
    choice.summary = " ".join(parts)
    if winner.entry is not None:
        choice.buy_note = f"{winner.entry.headline}. {winner.entry.status}"
    choice.against = [r.text for r in rows if r.winner and r.winner != _symbol(winner)][:3] + _weak_points(winner)
    earnings = winner.company.next_earnings_date
    if earnings and 0 <= (earnings - today).days <= EARNINGS_DAYS:
        choice.caveats.append(f"{_symbol(winner)} reports results on {earnings:%B %-d}: the price can jump either "
                              "way that day.")
    return choice
