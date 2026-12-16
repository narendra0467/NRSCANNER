"""The scan retold in plain English for someone new to investing.

``build_plain_report`` reads a finished ``ScanResult`` and produces a ``PlainReport``: one clear answer,
a seven-question report card, what is good, what to watch out for, whether the price looks fair, and —
when there is a trade plan — the buy price, the safety exit and the profit targets in everyday words.
It adds no analysis of its own: every number comes from the scan, and every piece is optional so a thin
result still produces a readable report.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Optional

from nrscanner import fmt
from nrscanner.models import (
    EntryPrice,
    EntryRow,
    FundamentalReport,
    Metric,
    PlainLevel,
    PlainPeer,
    PlainRating,
    PlainReport,
    PlainStep,
    PlainTerm,
    ScanResult,
    StockAnalysis,
)

QUESTIONS = {
    "valuation": "Is the price fair?",
    "profitability": "Does it make good money?",
    "growth": "Is it growing?",
    "health": "Is it financially safe?",
    "quality": "Are the profits real cash?",
    "capital": "Does it treat shareholders well?",
    "outlook": "What do the experts expect?",
}
PRICE_VIEWS = {
    "Deeply undervalued": "Looks cheap", "Undervalued": "Looks cheap", "Fairly valued": "About fair",
    "Fully valued": "A bit pricey", "Expensive": "Expensive", "Very expensive": "Very expensive",
}
RATING_PLAIN = {
    "strong_buy_candidate": "Top candidate to buy", "buy": "A buy setup is ready",
    "buy_on_pullback": "Buy on a small dip", "buy_on_breakout": "Buy if it breaks higher",
    "watchlist": "Good company — wait for a better moment", "near_miss": "Just below our quality bar",
    "neutral": "Nothing special right now", "avoid": "Avoid for now",
    "unverified": "Data problem — no answer",
}
GLOSSARY = [
    ("Score out of 100", "Our overall grade for the business: how profitable, growing, safe and fairly priced it is. "
                         "Above 70 passes our quality check."),
    ("Fair value", "Our estimate of what one share is really worth, based on the money the company is expected to "
                   "make. If the price is well below it, the share looks cheap."),
    ("Buy price (entry)", "The price at which the plan suggests buying. It is usually a little below today's price, "
                          "so you wait for a small dip instead of chasing."),
    ("Stop-loss", "A safety exit: the price at which you sell to keep a loss small if the trade goes wrong."),
    ("Take profit (TP)", "A price at which you sell part of your shares to lock in a gain. TP1 is the first target, "
                         "TP2 and TP3 are higher ones."),
    ("Reward to risk", "How much you could make compared with how much you could lose. 3 to 1 means the possible "
                       "gain is three times the possible loss."),
    ("Dividend", "Cash a company pays its shareholders, usually every three months."),
    ("Debt", "Money the company has borrowed. A little is normal; a lot makes a company fragile in bad times."),
    ("Analysts", "Professionals at banks and brokers who study the company and publish profit forecasts."),
    ("Competitors", "Other listed companies in the same business, analysed the same way so you can compare."),
    ("Support", "A price where a falling share has stopped and turned up before, because buyers stepped in. A natural "
                "place to buy."),
    ("Resistance", "A price where a rising share has stalled before, because sellers appeared. A natural place to "
                   "take profit."),
    ("Official filing", "The financial statements a company must send to the regulator (in the US, the SEC). They are "
                        "the source of truth; we compare our numbers with them."),
    ("Borderline", "The score is so close to the pass mark that a normal change in the share price could move it to "
                   "the other side. Treat it as a maybe."),
    ("Track record", "A list of every call this scanner has made and what the share price did afterwards. It is the "
                     "only real proof of whether the method works."),
]
# Measured on the recorded companies (see README, "How much to trust it"): the median fair value was 23% below the price.
CAUTIOUS_ESTIMATES = ("Bear in mind that our estimates run cautious: for a typical company they come out about a fifth "
                      "below the market price.")
# What has, and has not, been tested about the method. Kept in step with nrscanner.trust.METHOD_EVIDENCE.
EVIDENCE = [
    "Tested: the buy plans. On 87 stocks over three years (5,981 plans, never looking ahead), orders near the "
    "market filled about half the time and the first target came before the stop about 4 times in 10. Winners were "
    "bigger than losers, so the average result was barely above break-even. A plan limits your loss; it does not "
    "predict the price.",
    "Not proven: the 0-100 score. It measures the quality of a business from its accounts. Whether high-scoring "
    "companies go on to beat the market has not been established, and the pass mark of 70 is a judgement.",
    "Being built: the scanner's own track record. Every call is written down the day it is made and graded "
    "against what the share price did next.",
]


def _rating(score: Optional[float]) -> tuple[str, str]:
    if score is None:
        return "Not rated", "neutral"
    if score >= 80:
        return "Excellent", "positive"
    if score >= 65:
        return "Good", "positive"
    if score >= 50:
        return "Fair", "neutral"
    if score >= 35:
        return "Weak", "negative"
    return "Poor", "negative"


def _metric(fundamental: FundamentalReport, metric_id: str) -> Optional[Metric]:
    for pillar in fundamental.pillars:
        for metric in pillar.metrics:
            if metric.id == metric_id:
                return metric
    return None


def _value(fundamental: FundamentalReport, metric_id: str) -> Optional[float]:
    metric = _metric(fundamental, metric_id)
    return metric.value if metric is not None else None


def _pct(value: Optional[float], decimals: int = 0) -> str:
    return fmt.pct(abs(value), decimals) if value is not None else ""


def _first_sentences(text: Optional[str], limit: int = 320) -> Optional[str]:
    if not text:
        return None
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    out = ""
    for sentence in sentences:
        if out and len(out) + len(sentence) + 1 > limit:
            break
        out = f"{out} {sentence}".strip()
        if len(out) >= limit * 0.55:
            break
    return out or text[:limit]


# ------------------------------------------------------------------------------------- report card
def _explain(pillar_id: str, stock: StockAnalysis) -> str:
    f, v = stock.fundamental, stock.valuation
    get = lambda mid: _value(f, mid)      # noqa: E731
    financial = f.template in ("bank", "insurer")
    ccy = stock.company.currency

    if pillar_id == "valuation":
        fair = v.fair_value
        if fair and not fair.reliable:
            view = PRICE_VIEWS.get(v.label, "")
            verdict = {"Looks cheap": "cheap", "About fair": "about right"}.get(view, "expensive")
            return ("Our valuation models do not fit this company well, so we cannot put a trustworthy number on what "
                    f"a share is worth. On everyday measures, such as the price compared with profits, it looks {verdict}.")
        if fair and fair.upside_pct is not None and fair.base:
            worth = fmt.price(fair.base, fair.currency)
            if fair.upside_pct >= 0.15:
                return f"The shares look cheap. We estimate a share is worth about {worth}, {_pct(fair.upside_pct)} above today's price."
            if fair.upside_pct > -0.10:
                return f"The price looks about right. We estimate a share is worth about {worth}, close to today's price."
            return f"The shares look expensive. We estimate a share is worth about {worth}, and today's price is {_pct(fair.margin_of_safety)} above that."
        return {"Looks cheap": "On the usual measures the shares look cheap.",
                "About fair": "On the usual measures the price looks about right.",
                }.get(PRICE_VIEWS.get(v.label, ""), "On the usual measures the shares look pricey."
                      if v.score is not None else "There is not enough information to judge the price.")

    if pillar_id == "profitability":
        if financial:
            roe = get("roe")
            if roe is None:
                return "Profit figures are not available."
            return (f"It earns about ${roe * 100:.0f} a year for every $100 its shareholders have invested. "
                    + ("That is a strong return for a financial company." if roe >= 0.13 else
                       "That is an average return." if roe >= 0.08 else "That is a weak return."))
        margin, roic = get("operating_margin"), get("roic") if get("roic") is not None else get("roic_avg")
        if margin is None:
            margin = get("operating_margin_avg") if get("operating_margin_avg") is not None else get("ffo_margin")
        if margin is None:
            return "Profit figures are not available."
        if margin <= 0:
            return "It is currently losing money on its day-to-day business."
        text = f"It keeps about ${margin * 100:.0f} of every $100 in sales as profit before interest and tax."
        if roic is not None and roic > 0:
            text += f" It earns about {roic * 100:.0f}% a year on the money put into the business."
        return text

    if pillar_id == "growth":
        last, quarter, ahead = get("revenue_growth_fy"), get("revenue_growth_q"), get("eps_growth_fwd")
        if last is None:
            last = get("revenue_cagr")
        bits = []
        if last is not None:
            bits.append(f"Sales {'grew' if last >= 0 else 'shrank'} {_pct(last)} last year")
        if quarter is not None and (last is None or abs(quarter - last) > 0.05):
            bits.append(f"{'and ' if bits else 'Sales '}{'grew' if quarter >= 0 else 'fell'} {_pct(quarter)} in the latest quarter")
        text = (" ".join(bits) + ".") if bits else ""
        if ahead is not None:
            text += f" Analysts expect profits to {'grow' if ahead >= 0 else 'fall'} about {_pct(ahead)} next year."
        return text.strip() or "Growth figures are not available."

    if pillar_id == "health":
        if financial:
            cushion = get("equity_to_assets")
            return (f"For every $100 of assets it holds about ${cushion * 100:.0f} of its own capital as a safety cushion."
                    if cushion is not None else "Balance-sheet figures are not available.")
        leverage, runway = _metric(f, "net_debt_to_ebitda"), get("cash_runway_years")
        text = ""
        if leverage is not None and leverage.value is not None:
            if leverage.value <= 0:
                text = "It has more cash than debt, which makes it very safe."
            else:
                level = "low" if leverage.value < 1.5 else "moderate" if leverage.value < 3 else "high"
                text = f"Its debt equals about {leverage.value:.1f} years of operating profit, which is {level}."
        elif leverage is not None and leverage.context.get("score_override") == 0.0:
            text = "It carries debt while its operations are losing money, which is risky."
        if runway is not None:
            text += f" At today's rate of spending its cash would last about {runway:.1f} years."
        return text.strip() or "Balance-sheet figures are not available."

    if pillar_id == "quality":
        if financial:
            steady = get("roe_stability")
            if steady is None:
                return "Not enough history to judge how steady its profits are."
            return ("Its profits have been steady from year to year." if steady < 0.03
                    else "Its profits swing noticeably from year to year." if steady < 0.08
                    else "Its profits swing a lot from year to year.")
        conversion = _metric(f, "cash_conversion")
        if conversion is None or conversion.value is None:
            reit = get("ocf_dividend_coverage")
            if reit is not None:
                return f"The cash it brings in covers its dividend {reit:.1f} times."
            return "It has no profit to turn into cash yet." if (conversion and conversion.reason) else "Cash-flow figures are not available."
        if conversion.value >= 0.9:
            return "Its reported profits show up as real cash in the bank."
        if conversion.value >= 0.6:
            return "Most, but not all, of its reported profit shows up as cash."
        return "Much of its reported profit does not show up as cash — a point to be careful about."

    if pillar_id == "capital":
        shares, yield_ = get("share_count_change"), stock.company.dividend_yield
        bits = []
        if shares is not None:
            if shares < -0.005:
                bits.append("It is buying back its own shares, so each share owns a little more of the company.")
            elif shares > 0.02:
                bits.append(f"It keeps issuing new shares (about {_pct(shares, 1)} more each year), which shrinks each owner's slice.")
            else:
                bits.append("Its number of shares is steady.")
        if yield_ and yield_ > 0.001:
            bits.append(f"It pays a dividend of about {_pct(yield_, 1)} a year.")
        else:
            bits.append("It does not pay a dividend.")
        return " ".join(bits)

    if pillar_id == "outlook":
        revision, rating = get("eps_revision_90d"), get("analyst_rating")
        bits = []
        if revision is not None:
            bits.append("Analysts have raised their profit forecasts recently." if revision > 0.02
                        else "Analysts have cut their profit forecasts recently." if revision < -0.02
                        else "Analysts' profit forecasts have been steady.")
        if rating is not None:
            bits.append("Most analysts rate the shares a buy." if rating <= 2.2
                        else "Analysts are mostly neutral (hold)." if rating <= 3.2 else "Analysts lean towards sell.")
        return " ".join(bits) or "No analyst coverage is available."
    return ""


def _report_card(stock: StockAnalysis) -> list[PlainRating]:
    card = []
    for pillar in stock.fundamental.pillars:
        question = QUESTIONS.get(pillar.id)
        if not question:
            continue
        score = pillar.score if pillar.sufficient else None
        rating, tone = _rating(score)
        explanation = _explain(pillar.id, stock) if score is not None else "There is not enough information to answer this."
        card.append(PlainRating(question=question, rating=rating, tone=tone, score=score, explanation=explanation))
    return card


# -------------------------------------------------------------------------------------------- plan
def _plan(stock: StockAnalysis, result: ScanResult) -> tuple[str, str, str, list[PlainStep]]:
    f = stock.fundamental
    name = stock.company.symbol
    plan = stock.technical.plan if stock.technical else None
    if stock.trust is not None and stock.trust.blocking:
        return ("No trade plan — the data did not pass our checks", "negative",
                "We do not give buy or sell prices when the numbers behind them cannot be relied on.",
                [PlainStep(title="What to do", text="Nothing, for now. Run the scan again tomorrow: data errors at the "
                                                    "source are often corrected within a day or two."),
                 PlainStep(title="If it keeps failing", text="Read the company's latest results on its own investor "
                                                             "relations page before making any decision.")])
    if plan is None:
        if stock.technical_status == "unavailable":
            return ("No trade plan available", "neutral",
                    "The price chart could not be analysed, so there are no buy or sell prices this time.", [])
        return ("No trade plan — it did not pass the quality check", "negative",
                f"We only work out buy and sell prices for companies that score above {f.gate_threshold:.0f} out of 100. "
                f"{name} scored {f.score:.0f}, so the sensible move is to leave it alone for now.",
                [PlainStep(title="What would change this", text=f"A score above {f.gate_threshold:.0f}. Check again after "
                           "the company's next quarterly results.")])
    ccy = plan.currency
    money = lambda v: fmt.price(v, ccy)      # noqa: E731
    forced = not f.passed_gate                # the chart plan was requested for a company below the bar
    passes = (f"{name} did not pass our quality check (it scored {f.score:.0f}; the bar is {f.gate_threshold:.0f}). "
              "The chart prices are shown for information." if forced else f"{name} passes the quality check")
    borderline = bool(stock.trust and stock.trust.score_range and stock.trust.score_range.state == "borderline_pass")
    if not plan.has_entry:
        waits = (plan.triggers_plain or plan.triggers)[:3]
        steps = [PlainStep(title="Wait for" if index == 0 else "Or wait for", text=_sentence(t)) for index, t in enumerate(waits)]
        for note in plan.management[:1]:
            steps.append(PlainStep(title="If that happens", text=_sentence(note)))
        if plan.if_rises is not None:                 # the second way in: the price may never come back down
            steps.append(PlainStep(title="If the price goes up instead", text=plan.if_rises.text))
            steps.append(PlainStep(title="Why two ways in?", text=plan.if_rises.why))
        # Prefer the measured evidence over chart vocabulary when explaining why not to buy today.
        tested = [r for r in plan.rationale[1:] if r.startswith(("Tested on", "In the same test"))]
        for note in (tested or ([] if plan.wait_plain else plan.rationale[1:2]))[:1]:
            steps.append(PlainStep(title="Why not just buy now?", text=_sentence(note)))
        why = _sentence(plan.wait_plain or (plan.rationale[0] if plan.rationale else "The chart is not offering a good moment to buy."))
        if stock.company.next_earnings_date:
            steps.append(PlainStep(title="Check again", text=f"After the next results on {_long_date(stock.company.next_earnings_date)}, "
                                                             "or once one of the conditions above happens."))
        if forced:
            return ("Below our quality bar — and the chart says wait", "negative", f"{passes} It says to wait. {why}", steps)
        if borderline:
            return ("Only just passes — and the chart says wait", "neutral",
                    f"{name} passes the quality check only narrowly, and the price chart says to wait. {why}", steps)
        if plan.if_rises is not None:
            return ("Good company — two ways to buy, neither at today's price", "neutral",
                    f"{passes}. Today's price is not a good place to buy: either it dips to the buy zone, or it proves "
                    f"itself by closing above {money(plan.if_rises.trigger)}. Whichever comes first is the one to act on. {why}",
                    steps)
        return ("Good company — but do not buy yet", "neutral",
                f"{passes}, but the price chart says to wait. {why}", steps)

    steps = []
    gap = (plan.entry / plan.last_price - 1.0) if plan.entry and plan.last_price else None
    where = ""
    if gap is not None:
        where = (f" That is {_pct(gap, 1)} below today's price of {money(plan.last_price)}, so you wait for a small dip."
                 if gap < -0.002 else f" That is {_pct(gap, 1)} above today's price: you buy only if it climbs through that level."
                 if gap > 0.002 else " That is today's price.")
    zone = (f" Anywhere between {money(plan.entry_zone_low)} and {money(plan.entry_zone_high)} is fine."
            if plan.entry_zone_low and plan.entry_zone_high else "")
    steps.append(PlainStep(title="1. Buy price", text=f"Place an order to buy at about {money(plan.entry)}.{zone}{where}"))
    steps.append(PlainStep(title="2. Safety exit (stop-loss)",
                           text=f"If the price falls to {money(plan.stop)}, sell. That keeps the loss to about "
                                f"{_pct(plan.stop_pct, 1)} per share if the trade goes wrong."))
    if plan.targets:
        parts = []
        for index, target in enumerate(plan.targets):
            share = "a third" if index < len(plan.targets) - 1 else "the rest"
            parts.append(f"sell {share} at {money(target.price)} (a gain of {_pct(target.gain_pct, 1)})")
        steps.append(PlainStep(title="3. Take profit", text=_sentence(", then ".join(parts))))
    if plan.position and plan.position.shares:
        p = plan.position
        steps.append(PlainStep(title="4. How much to buy",
                               text=f"With a {_whole(p.account_size, ccy)} account, buy about {p.shares:,} shares "
                                    f"(about {_whole(p.position_value, ccy)}). If the safety exit is hit, you lose about "
                                    f"{_whole(p.risk_amount, ccy)} — roughly {_pct(p.risk_amount / p.account_size if p.account_size else None, 1)} of the account."))
    if plan.reward_risk:
        steps.append(PlainStep(title="Is it worth it?",
                               text=f"You could make about {plan.reward_risk:.1f} times what you risk. "
                                    "Above 2 is generally considered a worthwhile trade."))
    if plan.if_rises is not None and plan.action == "buy_limit_pullback":
        steps.append(PlainStep(title="If the price goes up instead", text=plan.if_rises.text))
        steps.append(PlainStep(title="Why two ways in?", text=plan.if_rises.why))
    steps.append(PlainStep(title="When to drop the plan",
                           text="If the order has not been filled within two weeks, cancel it and run the scan again. "
                                "Prices and conditions change."))
    for warning in plan.warnings[:2]:
        steps.append(PlainStep(title="Careful", text=_sentence(warning)))
    if plan.evidence:
        steps.append(PlainStep(title="How often does this work?", text=" ".join(_sentence(e) for e in plan.evidence[:3])))
    label = {"buy_limit_pullback": "Buy on a small dip", "buy_stop_breakout": "Buy if the price breaks higher",
             "buy_now": "Buy at today's price"}.get(plan.action, "Buy")
    if forced:
        return (f"Below our quality bar — chart prices for information: {label.lower()}", "neutral",
                f"{passes} The chart does offer an entry, but the business did not earn it: treat this as information, "
                "not a recommendation.", steps)
    if borderline:
        return (f"An optional plan: {label.lower()}", "neutral",
                f"{name} passes the quality check only narrowly. The price chart does offer a sensible place to buy; "
                "if you act on it, follow the steps in order and keep the amount small.", steps)
    return (f"The plan: {label.lower()}", "positive",
            f"{passes} and the price chart offers a sensible place to buy. Follow the steps in order.", steps)


# ------------------------------------------------------------------------------------- key prices
def _key_prices(stock: StockAnalysis) -> tuple[str, str, str, list[PlainLevel]]:
    """(title, intro, tone, rows): where to buy, where to stop buying, where to get out, where to take profit.

    Rows come from the plan's price ladder. On a "wait" they are prices to watch, and the intro says why
    they are not an order. With no ladder at all, the nearest support and resistance levels are listed."""
    technical = stock.technical
    plan = technical.plan if technical else None
    if plan is None or (stock.trust is not None and stock.trust.blocking):
        return "", "", "neutral", []
    ccy = plan.currency
    money = lambda v: fmt.price(v, ccy)      # noqa: E731
    last = stock.company.price or plan.last_price        # the same price the top of the report quotes
    rows = [PlainLevel(kind="now", label="Today's price", price=money(last), note="The last traded price.")]

    def away(level: float) -> str:
        if not last:
            return ""
        gap = level / last - 1.0
        return "at today's price" if abs(gap) < 0.002 else f"{_pct(gap, 1)} {'above' if gap > 0 else 'below'} today's price"

    ladder = plan.ladder
    if ladder is None or not ladder.buy or not ladder.stop:
        supports = sorted((lv for lv in technical.levels if lv.kind == "support" and last and lv.price < last),
                          key=lambda lv: -lv.price)[:2]
        resistances = sorted((lv for lv in technical.levels if lv.kind == "resistance" and last and lv.price > last),
                             key=lambda lv: lv.price)[:3]
        for index, level in enumerate(supports):
            rows.append(PlainLevel(kind="support", tone="positive", price=money(level.price),
                                   label="Support (buyers may step in)" if index == 0 else "Next support below",
                                   note=f"{away(level.price).capitalize()}. A price where buyers have stepped in before."))
        for index, level in enumerate(resistances):
            rows.append(PlainLevel(kind="resistance", tone="neutral", price=money(level.price),
                                   label="Resistance (sellers may appear)" if index == 0 else "Next resistance above",
                                   note=f"{away(level.price).capitalize()}. A price where sellers have turned it back before."))
        if len(rows) == 1:
            return "", "", "neutral", []
        return ("Prices to watch — no buy price yet", "There is no sensible buy, stop or take-profit price at the moment. "
                "These are the nearest price levels where the share has turned before.", "neutral", rows)

    live, pending = ladder.status == "live", ladder.status == "pending"
    breakout = bool(last and ladder.buy > last * 1.002)
    has_zone = bool(ladder.buy_low and ladder.buy_high and ladder.buy_high / ladder.buy_low - 1.0 >= 0.002)
    separate_limit = bool(ladder.buy_high and ladder.buy_high / ladder.buy - 1.0 >= 0.002)
    buy_note = ("The price to place a buy order at." if live else "Where the buy order would go once the wait is over."
                if pending else "Where a buyer would come in. For reference only: this is not a trade today.")
    if breakout:
        rows.append(PlainLevel(kind="buy", tone="positive", label="Buy only if the price rises to", price=money(ladder.buy),
                               note=f"{away(ladder.buy).capitalize()}. Climbing through this level shows buyers are in control."))
    else:
        if has_zone:
            rows.append(PlainLevel(kind="buy", tone="positive", label="Buy zone (support)",
                                   price=f"{money(ladder.buy_low)} – {money(ladder.buy_high)}",
                                   note=f"The top of the zone is {away(ladder.buy_high)}. Buyers have stepped in around here before."))
        rows.append(PlainLevel(kind="buy", tone="positive",
                               label="Best buy price" if separate_limit else "Buy price — and stop buying above it",
                               price=money(ladder.buy),
                               note=f"{away(ladder.buy).capitalize()}. {buy_note}"
                                    + ("" if separate_limit else " Paying more means chasing the price.")))
    if ladder.buy_high and (separate_limit or breakout):
        rows.append(PlainLevel(kind="limit", tone="neutral", label="Stop buying above", price=money(ladder.buy_high),
                               note="Above this you would be chasing: the safety exit gets too far away for the gain on offer."))
    rows.append(PlainLevel(kind="stop", tone="negative", label="Stop-loss (sell if it falls to)", price=money(ladder.stop),
                           note=f"{_pct(ladder.stop_pct, 1)} below the buy price. Selling here keeps the loss small if "
                                "the trade goes wrong."))
    for index, target in enumerate(ladder.targets):
        share = "Sell the rest here" if index == len(ladder.targets) - 1 and index > 0 else "Sell a third here"
        rows.append(PlainLevel(kind="target", tone="positive", label=f"Take profit {index + 1}", price=money(target.price),
                               note=f"{_pct(target.gain_pct, 1)} above the buy price. {share}: {target.basis}."))
    first = ladder.targets[0] if ladder.targets else None
    odds = (f" From the buy price, the first take-profit is {_pct(first.gain_pct, 1)} up and the stop-loss is "
            f"{_pct(ladder.stop_pct, 1)} down." if first and first.gain_pct is not None and ladder.stop_pct is not None else "")
    if live:
        return ("Key prices for this plan", "The same plan as a price list: where to buy, when to stop buying, where to "
                "get out if it goes wrong, and where to take profit." + odds, "positive", rows)
    if pending:
        return ("Key prices — to use only when the wait is over", f"{ladder.note or ''} Run the scan again before acting: "
                "these levels move." + odds, "neutral", rows)
    return ("Prices to watch — not a buy signal", f"{ladder.note or ''} The list shows where support is, where a safety "
            "exit would have to go, and where sellers are likely to appear." + odds, "neutral", rows)


# ------------------------------------------------------------------------------------- entry price
BUY_WORDS = {"buy_limit_pullback": "buy on a small dip", "buy_stop_breakout": "buy if the price breaks higher",
             "buy_now": "buy at today's price"}


def entry_price(stock: StockAnalysis) -> EntryPrice:
    """The entry price for one stock, whatever its score: the box at the top of every report.

    A plan with an entry gives its own prices. A plan that says wait gives the prices a buyer would use at the
    nearest support (its price ladder), and the status says why the scanner itself waits. Below the pass mark
    the same prices are shown with the score beside them: information, not a buy. Data that failed a critical
    check gets no prices at all. Adds no new numbers: everything comes from the trade plan."""
    company, f = stock.company, stock.fundamental
    name = company.symbol
    plan = stock.technical.plan if stock.technical else None
    ccy = plan.currency if plan else company.currency
    money = lambda v: fmt.price(v, ccy)      # noqa: E731
    if stock.trust is not None and stock.trust.blocking:
        return EntryPrice(state="none", currency=ccy, headline="No entry price", tone="negative",
                          status="The data for this company failed a basic check, so no prices are given.")
    if plan is None:
        return EntryPrice(state="none", currency=ccy, headline="No entry price",
                          status="The price chart could not be analysed this time. Run the scan again later.")
    last = company.price or plan.last_price
    passed = f.passed_gate
    rows: list[EntryRow] = []

    def gap(level: float) -> float:
        return level / last - 1.0 if last else 0.0

    def vs_today(level: float) -> str:
        if not last:
            return ""
        g = gap(level)
        return "at today's price" if abs(g) < 0.002 else f"{_pct(g, 1)} {'above' if g > 0 else 'below'} today's {money(last)}"

    def add_prices(entry: float, low, high, stop: float, stop_pct, target) -> None:
        g = gap(entry)
        label = "Buy if it rises to" if g > 0.002 else "Buy on a dip to" if g < -0.002 else "Buy at about"
        zone = f"Buy zone {money(low)} – {money(high)}; " if low and high and high / low - 1.0 >= 0.002 else ""
        rows.append(EntryRow(kind="buy", label=label, price=money(entry), note=_sentence(zone + vs_today(entry))))
        rows.append(EntryRow(kind="stop", label="Stop-loss", price=money(stop),
                             note=f"Sell if it falls to this: {_pct(stop_pct, 1)} below the entry."))
        if target is not None and target.price:
            rows.append(EntryRow(kind="target", label="First target", price=money(target.price),
                                 note=f"{_pct(target.gain_pct, 1)} above the entry. Sell a third of the shares here."))

    def add_other_way() -> None:
        rise = plan.if_rises
        if rise is not None and rise.trigger:
            rows.append(EntryRow(kind="signal", label="Or, if it rises first", price=money(rise.trigger),
                                 note=f"Buy after a daily close above this ({vs_today(rise.trigger)}), at about "
                                      f"{money(rise.entry)}, with a stop-loss at {money(rise.stop)}."))
            return
        above = [sig for sig in plan.signals if last and sig.price > last * 1.002]
        if above:
            sig = above[0]
            what = f"{sig.label[0].upper()}{sig.label[1:]}, " if sig.label else ""
            rows.append(EntryRow(kind="signal", label="Or wait for a close above", price=money(sig.price),
                                 note=f"{what}{vs_today(sig.price)}. Scan again once it closes above this: the "
                                      "scanner then works out a fresh plan."))

    below = (f"{name} scored {f.score:.0f}, below our pass mark of {f.gate_threshold:.0f}, so the scanner does not "
             "recommend buying it. These prices come from the chart alone: information, not a buy.")
    ladder = plan.ladder
    if plan.has_entry and plan.entry and plan.stop:
        add_prices(plan.entry, plan.entry_zone_low, plan.entry_zone_high, plan.stop, plan.stop_pct,
                   plan.targets[0] if plan.targets else None)
        if plan.action == "buy_limit_pullback":
            add_other_way()
        if passed:
            narrow = bool(stock.trust and stock.trust.score_range and stock.trust.score_range.state == "borderline_pass")
            status = (f"This is the scanner's plan for {name}: {BUY_WORDS.get(plan.action, 'buy')}. "
                      + ("It only just passes the quality check, so keep the amount small. " if narrow else "")
                      + "The full steps are further down.")
        else:
            status = below
        return EntryPrice(state="buy" if passed else "below_bar", headline=f"Entry price {money(plan.entry)}",
                          price=plan.entry, currency=ccy, status=status,
                          tone="positive" if passed else "neutral", rows=rows)

    # The prices shown come from the ladder, so its note is the reason that fits them. A falling share's own
    # reason (wait for the trend to turn) is said too; other plan reasons are about a different level and
    # would only contradict it.
    note = ladder.note if ladder else None
    trend = plan.setup in ("downtrend", "breakdown")
    why_wait = " ".join(part for part in ((plan.wait_plain if trend or not note else None), note) if part)
    if ladder is not None and ladder.buy and ladder.stop:
        add_prices(ladder.buy, ladder.buy_low, ladder.buy_high, ladder.stop, ladder.stop_pct,
                   ladder.targets[0] if ladder.targets else None)
        add_other_way()
        status = (f"The scanner itself says wait, so this is not an order today. {why_wait}" if passed
                  else f"{below} The chart also says wait. {why_wait}")
        return EntryPrice(state="wait" if passed else "below_bar", headline=f"Entry price {money(ladder.buy)}",
                          price=ladder.buy, currency=ccy, status=status.strip(), tone="neutral", rows=rows)

    # No price ladder: no solid support below today's price to hang a buy order and a stop-loss on.
    supports = sorted((lv for lv in stock.technical.levels if lv.kind == "support" and last and lv.price < last),
                      key=lambda lv: -lv.price)
    if supports:
        level = supports[0]
        rows.append(EntryRow(kind="support", label="Nearest support", price=money(level.price),
                             note=_sentence(f"{vs_today(level.price)}; buyers have stepped in around here before")))
        headline, price = f"Possible entry near {money(level.price)}", level.price
        missing = ("There is no full plan: the support below is too weak to put a stop-loss and profit targets "
                   "around, so treat this price as a rough guide.")
    else:
        headline, price = "No entry price yet", None
        missing = ("The share is below every price where buyers have stepped in before, so there is no sensible "
                   "place for a buy order or a stop-loss yet.")
    add_other_way()
    status = (f"The scanner itself says wait. {plan.wait_plain or ''} {missing}" if passed else f"{below} {missing}")
    return EntryPrice(state="wait" if passed else "below_bar", headline=headline, price=price, currency=ccy,
                      status=" ".join(status.split()), tone="neutral", rows=rows)


def _whole(amount: Optional[float], currency: str) -> str:
    """Money written out in full ("$19,563"), which reads more easily than "$19.6K"."""
    return f"{fmt.currency_symbol(currency)}{amount:,.0f}" if amount is not None else fmt.DASH


def _long_date(value) -> str:
    return f"{value:%B} {value.day}, {value.year}"


def _sentence(text: str) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    text = text[0].upper() + text[1:]
    return text if text[-1] in ".!?" else text + "."


# ------------------------------------------------------------------------------------------- build
def build_plain_report(result: ScanResult) -> PlainReport:
    stock = result.target
    company, f, v = stock.company, stock.fundamental, stock.valuation
    ccy = company.currency
    plan = stock.technical.plan if stock.technical else None
    card = _report_card(stock)
    plan_title, plan_tone, plan_intro, plan_steps = _plan(stock, result)
    levels_title, levels_intro, levels_tone, levels = _key_prices(stock)

    # ---- the one-line answer
    trust = stock.trust
    state = trust.score_range.state if (trust and trust.score_range) else None
    gate_text = f"{f.gate_threshold:.0f}"
    if trust is not None and trust.blocking:
        answer, tone = "Can't say — the numbers do not check out", "negative"
        reason = (f"The data for {company.name} failed a basic check, so its score of {f.score:.0f} and everything built "
                  f"on it cannot be relied on. {trust.blocking_reason or ''}").strip()
    elif f.passed_gate and state == "borderline_pass" and plan is not None and plan.has_entry:
        answer, tone = "Maybe — it only just passes", "neutral"
        reason = (f"{company.name} scores {f.score:.0f} out of 100, just above our pass mark of {gate_text}. An ordinary "
                  "move in the share price could put it back below, so read the buy plan as an option, not a clear yes.")
    elif f.passed_gate and state == "borderline_pass":
        answer, tone = "Borderline — it only just passes, and the chart says wait", "neutral"
        reason = (f"{company.name} scores {f.score:.0f} out of 100, just above our pass mark of {gate_text}, and the price "
                  "chart does not offer a good moment to buy yet.")
    elif f.passed_gate and plan is not None and plan.has_entry:
        answer, tone = "Yes — worth buying, at the right price", "positive"
        reason = (f"{company.name} passes our quality check with {f.score:.0f} out of 100, and the price chart offers "
                  f"a sensible place to buy near {fmt.price(plan.entry, ccy)}.")
    elif f.passed_gate:
        answer, tone = "A good company — but wait before buying", "neutral"
        reason = (f"{company.name} passes our quality check with {f.score:.0f} out of 100, but the price chart does not "
                  "offer a good moment to buy yet.")
    elif state == "borderline_fail":
        answer, tone = "Borderline — just below our pass mark", "neutral"
        reason = (f"{company.name} scores {f.score:.0f} out of 100, a whisker under the {gate_text} we ask for. A small "
                  "move in the share price could tip it over, so it is one to watch rather than one to rule out.")
    elif f.score >= f.gate_threshold - 10:
        answer, tone = "Not yet — close, but below our bar", "neutral"
        reason = (f"{company.name} scores {f.score:.0f} out of 100. We only recommend looking for a buy price above "
                  f"{f.gate_threshold:.0f}.")
    elif f.score >= 50:
        answer, tone = "No — nothing special right now", "negative"
        reason = f"{company.name} scores {f.score:.0f} out of 100, well short of the {f.gate_threshold:.0f} needed."
    else:
        answer, tone = "No — avoid for now", "negative"
        reason = f"{company.name} scores only {f.score:.0f} out of 100: the business has serious weaknesses."
    weakest = min((r for r in card if r.score is not None), key=lambda r: r.score, default=None)
    strongest = max((r for r in card if r.score is not None), key=lambda r: r.score, default=None)
    if strongest and weakest and strongest is not weakest and not (trust is not None and trust.blocking):
        reason += (f" Its best point: \"{strongest.question}\" ({strongest.rating.lower()}). "
                   f"Its weakest: \"{weakest.question}\" ({weakest.rating.lower()}).")

    # ---- price check
    fair = v.fair_value
    if fair and not fair.reliable:
        used = [m.fair_value for m in v.models if m.weight > 0 and m.fair_value]
        view = PRICE_VIEWS.get(v.label, "")
        price_tone = "positive" if view == "Looks cheap" else "neutral" if view == "About fair" else "negative"
        spread = (f" Our models gave answers from {fmt.price(min(used), fair.currency)} to {fmt.price(max(used), fair.currency)}, "
                  f"against today's price of {fmt.price(fair.price, fair.currency)}." if used else "")
        if used and min(used) > fair.price:
            why = (" When a price sits this far below what the company's own numbers suggest, the market usually fears "
                   "something the accounts do not show yet, so do not treat those figures as a target.")
        else:
            why = (" Models like ours suit steady businesses; they misjudge fast-growing or unusual ones, so do not treat "
                   "those figures as a target.")
        price_check = ("We cannot give a trustworthy estimate of what one share is worth." + spread + why +
                       " What we can say: on everyday measures, such as the price compared with profits, the shares look "
                       f"{ {'Looks cheap': 'cheap', 'About fair': 'about right'}.get(view, 'expensive') }.")
    elif fair and fair.base and fair.upside_pct is not None:
        if fair.upside_pct >= 0.15:
            price_tone, view = "positive", "cheap"
        elif fair.upside_pct > -0.10:
            price_tone, view = "neutral", "about right"
        else:
            price_tone, view = "negative", "expensive"
        price_check = (f"We estimate one share is worth about {fmt.price(fair.base, fair.currency)} "
                       f"(it could reasonably be anywhere from {fmt.price(fair.bear, fair.currency)} to "
                       f"{fmt.price(fair.bull, fair.currency)}). Today it costs {fmt.price(fair.price, fair.currency)}, "
                       f"which is {_pct(fair.margin_of_safety)} {'below' if fair.upside_pct >= 0 else 'above'} our estimate — "
                       f"so the price looks {view}. {CAUTIOUS_ESTIMATES}")
    else:
        price_tone = "neutral"
        price_check = ("We could not work out a reliable estimate of what a share is worth"
                       + (" because the company is not making a profit yet." if "loss_making" in f.overlays else "."))

    # ---- good / watch out
    good = [r.explanation for r in sorted(card, key=lambda r: -(r.score or 0)) if r.tone == "positive"][:4]
    watch = [r.explanation for r in sorted(card, key=lambda r: (r.score or 0)) if r.tone == "negative"][:3]
    for flag in f.flags:
        if flag.severity in ("critical", "warning") and len(watch) < 6:
            watch.append(f"{flag.title}. {flag.message}")
    if stock.risk.label in ("High", "Extreme"):
        watch.append("The share price swings a lot, so expect big moves up and down.")
    for flag in stock.risk.flags:
        if flag.code == "earnings_soon":
            watch.append("The company reports results within a week. Prices often jump or drop sharply on that day.")
    for warning in stock.warnings[:1]:
        watch.append(warning)
    if trust is not None:
        for check in trust.checks:
            if check.status == "fail":
                watch.insert(0, f"{check.title}. {check.detail}")
        if trust.score_range and trust.score_range.forecast_dependent:
            watch.insert(0, f"It passes only because of analysts' forecasts. On the results it has actually reported, "
                            f"it would score {trust.score_range.reported_only:.0f}.")

    # ---- competitors
    peers = []
    for other in sorted(result.stocks, key=lambda s: s.verdict.rank or 99):
        other_range = other.trust.score_range if other.trust else None
        on_the_line = bool(other_range and other_range.state.startswith("borderline"))
        unreliable = bool(other.trust and other.trust.blocking)
        view = RATING_PLAIN.get(other.verdict.rating, other.verdict.rating_label or "")
        if on_the_line and not unreliable:
            view = (f"Only just passes — {view[0].lower()}{view[1:]}" if other.fundamental.passed_gate
                    else "On the pass mark — one to watch")
        peers.append(PlainPeer(
            symbol=other.company.symbol, name=other.company.name, score=other.fundamental.score,
            grade=other.fundamental.grade, passed=other.fundamental.passed_gate,
            price_view=PRICE_VIEWS.get(other.valuation.label, "Can't tell"), one_liner=view,
            is_target=other.company.is_target, borderline=on_the_line, reliable=not unreliable))
    verdict = result.verdict
    if verdict.none_qualify or not verdict.winner:
        best = ("None of the companies we compared passes the quality check right now, so there is no clear pick "
                "in this group.") if len(result.stocks) > 1 else ""
    elif verdict.winner_is_target:
        best = (f"{company.symbol} is the strongest of the {len(result.stocks)} companies we compared."
                if len(result.stocks) > 1 else "")
        if best and state == "borderline_pass":
            best += " It only just passes our quality check, though, so this is not a clear winner."
    else:
        winner = next((s for s in result.stocks if s.company.symbol == verdict.winner), None)
        best = (f"Of the {len(result.stocks)} companies we compared, {verdict.winner_name or verdict.winner} "
                f"({verdict.winner}) comes out on top overall")
        if winner is not None and round(winner.fundamental.score) > round(f.score):
            best += f", with a score of {winner.fundamental.score:.0f} against {f.score:.0f} for {company.symbol}."
        elif winner is not None:
            best += (f". Its score ({winner.fundamental.score:.0f}) is no higher than {company.symbol}'s ({f.score:.0f}); "
                     "it ranks first because its share price and price chart look better.")
        else:
            best += "."
        winner_range = winner.trust.score_range if (winner and winner.trust) else None
        if winner_range is not None and winner_range.state.startswith("borderline"):
            best += " It only just passes our quality check, though, so this is not a clear winner."
        else:
            best += f" It may be a better place for your money than {company.symbol}."

    extended_text = None
    if company.extended_price is not None and company.extended_session:
        extended_text = (f"{company.extended_session}: {fmt.price(company.extended_price, ccy)} "
                         f"({fmt.pct(company.extended_change_pct, 1, signed=True)} vs the close"
                         + (f", {company.extended_time}" if company.extended_time else "") + ")")
        if plan is None and company.extended_change_pct is not None and abs(company.extended_change_pct) >= 0.02:
            watch.append(f"The price moved {_pct(company.extended_change_pct, 1)} "
                         f"{'up' if company.extended_change_pct > 0 else 'down'} in {company.extended_session.lower()} "
                         "trading, after the close this report is based on.")
    score_text = (f"{f.score:.0f} out of 100 (grade {f.grade}). "
                  + (f"That is above {f.gate_threshold:.0f}, so it passes our quality check."
                     if f.passed_gate else f"It needs more than {f.gate_threshold:.0f} to pass our quality check."))
    score_range = trust.score_range if trust else None
    range_text = ""
    if score_range is not None:
        digits = 1 if score_range.state.startswith("borderline") else 0
        range_text = (f"Likely range {score_range.low:.{digits}f} to {score_range.high:.{digits}f}: where the score "
                      "lands after an ordinary month's price move, or with the seven parts weighted a little differently.")
    source_text, source_url = "", None
    if trust is not None:
        official = trust.official
        if official.available:
            filed = f" filed on {_long_date(date.fromisoformat(official.filed))}" if official.filed else ""
            source_text = (f"Figures compared with the company's {official.form or 'filing'}{filed} with the US "
                           "Securities and Exchange Commission (SEC EDGAR, the regulator's public database).")
            source_url = official.url
        else:
            source_text = f"No comparison with official filings: {official.reason or 'none were found'}."
    return PlainReport(
        symbol=company.symbol, name=company.name, date=_long_date(result.as_of),
        price_text=fmt.price(company.price, ccy), extended_text=extended_text, answer=answer, answer_tone=tone, answer_reason=reason,
        score=f.score, grade=f.grade, gate=f.gate_threshold, passed=f.passed_gate, score_text=score_text,
        what_it_does=_first_sentences(company.summary), report_card=card, price_check=price_check,
        price_tone=price_tone, good=good, watch_out=watch[:7], plan_title=plan_title, plan_tone=plan_tone,
        plan_intro=plan_intro, plan_steps=plan_steps, peers=peers, best_pick=best,
        glossary=[PlainTerm(term=term, meaning=meaning) for term, meaning in GLOSSARY],
        disclaimer=("This report is a research aid, not financial advice. It is produced automatically from public data "
                    "(Yahoo Finance, compared with official filings where they exist), which can be late or wrong. "
                    "Never invest money you cannot afford to lose, and consider speaking to a licensed adviser before buying."),
        levels_title=levels_title, levels_intro=levels_intro.strip(), levels_tone=levels_tone, levels=levels,
        trust_level=trust.level if trust else "", trust_label=trust.label if trust else "",
        trust_headline=trust.headline if trust else "", trust_points=list(trust.points) if trust else [],
        trust_checks=list(trust.checks) if trust else [], trust_source=source_text, trust_source_url=source_url,
        score_range_text=range_text, score_low=score_range.low if score_range else None,
        score_high=score_range.high if score_range else None,
        history_text=trust.history.text if (trust and trust.history) else "", evidence=list(EVIDENCE))
