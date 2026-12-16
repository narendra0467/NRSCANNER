"""Adapter between the scanner's data / result models and the technical core.

``analyze``     CompanyData + MarketContext -> core engine -> TechnicalReport (score, levels, trade plan)
``build_chart`` candles, moving averages, RSI / MACD / relative-strength panes and event markers

The core (``technicals/core``) does the analysis: indicators, support / resistance zones, regime and
setup classification, and the entry / stop / target plan. This module prepares its inputs, scores the
chart 0-100, and translates the plan into plain language.
"""

from __future__ import annotations

from typing import Any, Optional

import numpy as np
import pandas as pd

from nrscanner import fmt
from nrscanner.core import Curve, curve_score, weighted_score
from nrscanner.datatypes import CompanyData, MarketContext, finite
from nrscanner.models import (
    Candle,
    ChartData,
    ChartMarker,
    Flag,
    FundamentalReport,
    Level,
    LinePoint,
    MarketSummary,
    Metric,
    Pillar,
    PositionSizing,
    PriceLadder,
    PriceSignal,
    RisePlan,
    RiskReport,
    ScanSettings,
    Target,
    TechnicalReport,
    TradePlan,
    ValuationReport,
)
from nrscanner.technicals import evidence
from nrscanner.technicals.core import indicators as I
from nrscanner.technicals.core.config import DEFAULT
from nrscanner.technicals.core.engine import TechResult
from nrscanner.technicals.core.engine import analyze as core_analyze
from nrscanner.technicals.core.inputs import TechInputs, reaction_session
from nrscanner.technicals.core.levels import Zone

OHLCV = ["Open", "High", "Low", "Close", "Volume"]
MAX_LEVELS_PER_SIDE = 7
LEVEL_WINDOW = 0.30                 # levels further than 30% from price are not listed

ACTION = {
    "limit_pullback": ("buy_limit_pullback", "Buy on pullback (limit order)"),
    "buy_stop_breakout": ("buy_stop_breakout", "Buy the breakout (buy-stop order)"),
    "market": ("buy_now", "Buy now (at market)"),
    "wait": ("wait", "Wait — no entry yet"),
}
SETUP_LABELS = {
    "uptrend_pullback": "Pullback within an uptrend",
    "uptrend_correction": "Deeper correction within an uptrend",
    "uptrend_extended": "Uptrend, stretched above its averages",
    "uptrend_continuation": "Uptrend continuation",
    "base_breakout": "Breakout from a base",
    "base_forming": "Base forming below resistance",
    "breakout_retest": "Retest of a breakout",
    "early_reversal": "Early reversal (reclaiming its averages)",
    "range_low": "Range — near the bottom", "range_mid": "Range — in the middle", "range_high": "Range — near the top",
    "capitulation": "Capitulation at major support",
    "downtrend": "Downtrend", "breakdown": "Breakdown below the 200-day average",
    "insufficient_history": "Too little price history",
}
REGIME_LABELS = {
    "strong_uptrend": "Strong uptrend", "uptrend": "Uptrend", "young_uptrend": "Young uptrend",
    "recovery": "Recovery", "range": "Range-bound", "downtrend": "Downtrend", "breakdown": "Breakdown",
    "insufficient_history": "Insufficient history",
}
WAIT_REASONS = {
    "no_long_setup_in_downtrend": "The stock is in a downtrend: no long entry until the structure repairs.",
    "earnings_blackout": "Earnings are days away: no new entry until after the report.",
    "rr_insufficient": "No entry offers enough reward for the risk at the nearby levels.",
    "extended": "Price is stretched far above its averages: wait for a pullback.",
    "insufficient_history": "Not enough price history to build a plan.",
    "illiquid": "The stock is too thinly traded for a disciplined entry and exit.",
}
# The same reasons and triggers for the beginner's report: no chart vocabulary.
PLAIN_WAIT = {
    "no_long_setup_in_downtrend": ("The share price has been falling for some time. It is safer to wait for signs that it "
                                   "is turning up than to guess where the fall will end."),
    "earnings_blackout": ("The company reports its results within days, and share prices often jump or drop sharply on "
                          "that day. Wait until the results are out."),
    "rr_insufficient": ("At today's price the possible gain is too small for the possible loss. A lower price would "
                        "make it worthwhile."),
    "extended": "The price has run up a long way very quickly. Wait for it to settle back.",
    "insufficient_history": "The shares have not traded for long enough to judge the price chart.",
    "illiquid": "Too few of these shares change hands each day to buy and sell them reliably.",
    "penny_stock": "The share price is too low for a dependable plan: tiny price steps become large percentage moves.",
    "stop_too_wide": ("To be safe, the exit price would have to sit too far below the buy price, so the possible loss "
                      "is too big for a sensible trade."),
    "no_support_in_reach": "There is no solid support close below today's price to buy against.",
    "volatility_untradeable": "The share price swings too wildly for a plan with a sensible safety exit.",
    "inconsistent": "The price levels do not line up into a sensible plan right now.",
    "shock_down_bar": "The price has just fallen sharply. Wait for it to settle before doing anything.",
}
TARGET_PLAIN = {
    "resistance": "a level where sellers have turned the price back before",
    "projection": "a projected level beyond the old highs",
    "r_multiple": "a set multiple of the amount at risk, because no earlier level qualifies",
    "anchor:fair_value": "our estimate of what a share is worth",
    "anchor:analyst_target": "the analysts' average price target",
}


def price_ladder(core, status: str, note: Optional[str] = None) -> Optional[PriceLadder]:
    """Buy zone, stop and targets of a core plan (live, preview or reference) as a ``PriceLadder``."""
    if core is None or not core.entry or not core.stop or core.stop >= core.entry:
        return None
    used = {u.get("role"): u for u in core.levels_used}
    targets = []
    for label, key, level, reward in (("TP1", "tp1", core.tp1, core.rr1), ("TP2", "tp2", core.tp2, core.rr2),
                                      ("TP3", "tp3", core.tp3, core.rr3)):
        if level:
            method = str((used.get(key) or {}).get("method") or "resistance")
            targets.append(Target(label=label, price=level, gain_pct=level / core.entry - 1.0, reward_risk=reward,
                                  basis=TARGET_PLAIN.get(method, TARGET_PLAIN["resistance"]), sell_fraction=1 / 3))
    return PriceLadder(status=status, buy_low=core.buy_zone_low, buy_high=core.buy_zone_high, buy=core.entry,   # type: ignore[arg-type]
                       stop=core.stop, stop_pct=(core.entry - core.stop) / core.entry, targets=targets,
                       reward_risk=core.rr1, note=note)


def _reference_note(reference) -> str:
    """Which rule keeps the reference levels from being a trade, in everyday words."""
    risk = (reference.entry - reference.stop) / reference.entry
    if reference.wait_reason == "stop_too_wide" and reference.risk_limit_pct:
        return (f"Not a buy signal: the safety exit would sit {risk * 100:.0f}% below the buy price, and we do not "
                f"accept a possible loss of more than {reference.risk_limit_pct * 100:.0f}% per share.")
    if reference.wait_reason == "rr_insufficient" and reference.rr1 is not None and reference.rr_required:
        return (f"Not a buy signal: the first profit target is only {reference.rr1:.1f} times the amount at risk, and "
                f"we ask for at least {reference.rr_required:g} times.")
    if reference.wait_reason == "volatility_untradeable":
        return "Not a buy signal: the share price swings too wildly for a sensible safety exit."
    if reference.wait_reason == "no_long_setup_in_downtrend":
        return "Not a buy signal: the share price is still falling. These are the prices to watch if it steadies."
    return "Not a buy signal yet: these are the prices to watch."


def plain_trigger(trigger: dict, money) -> str:
    """One wait-condition of the core plan in everyday words (falls back to the analyst text)."""
    kind, level, text = trigger.get("kind"), trigger.get("price"), str(trigger.get("text") or "")
    at = money(level) if level else "that level"
    if kind == "reclaim" and "200-day" in text:
        return (f"The share price closes back above its 200-day average (about {at}). That is its average price over "
                "roughly the last ten months; getting back above it suggests the long fall is over.")
    if kind == "reclaim":
        return (f"The share price closes back above its 50-day average (about {at} today), its average price over "
                "roughly the last ten weeks. That would be a first sign of recovery. This is the signal to watch if the "
                "share starts rising from here: the average moves, and comes down a little every day the share stays "
                "below it, so the price to beat gets nearer. In a test on 150 large US companies (2020–2025) the share "
                "got back above this line within a year almost every time, typically in about two weeks.")
    if kind == "capitulation":
        return f"A sharp drop to around {at}, where buyers have stepped in before, followed by a clear bounce."
    if kind == "close_above":
        return (f"The share price closes above {at} on busy trading, breaking through a level where sellers have "
                "turned it back before.")
    if kind == "pullback_to":
        return f"The share price dips to about {at} and holds there."
    if kind == "breakout_confirmation":
        return f"The share price closes above {at}."
    if kind == "history":
        return "More trading history."
    return text


def signals(triggers: list[dict], close: float, money) -> list[PriceSignal]:
    """The wait conditions of the core plan that name a price, nearest to today's price first."""
    out: list[PriceSignal] = []
    for trigger in triggers:
        level = finite(trigger.get("price"))
        if not level or level <= 0:
            continue
        kind, text = str(trigger.get("kind") or ""), str(trigger.get("text") or "")
        if kind == "reclaim":
            label = "its 200-day average" if "200-day" in text else "its 50-day average"
        elif kind in ("close_above", "breakout_confirmation"):
            label = "a level where sellers have turned the price back before"
        elif kind in ("pullback_to", "capitulation"):
            label = "a level where buyers have stepped in before"
        elif kind == "stabilisation":
            label = "the high of the last trading day"
        else:
            label = ""
        out.append(PriceSignal(kind=kind, price=float(level), label=label, text=plain_trigger(trigger, money)))
    return sorted(out, key=lambda s: abs(s.price - close))


FLAG_TEXT = {
    "weekly_confirms": "The weekly trend confirms the daily setup.",
    "rs_confirms": "The stock is outperforming its benchmark.",
    "rs_diverges": "The stock is lagging its benchmark.",
    "weekly_against": "The weekly trend does not confirm the daily setup.",
    "earnings_blackout": "Earnings are within three sessions.",
    "earnings_caution": "Earnings are within ten sessions: position size reduced.",
    "volatility_extreme": "Volatility is extreme: wider stop, smaller size.",
    "market_risk_off": "The broad market is risk-off: a higher reward-to-risk is required.",
    "gap_today": "The stock gapped today: levels may still be settling.",
    "shock_bar": "The last bar was an unusually large move.",
}
KIND_LABELS = {
    "pivot_zone": "prior swing highs/lows", "sma50": "50-day average", "sma100": "100-day average",
    "sma150": "150-day average", "sma200": "200-day average", "sma20": "20-day average", "ema21": "21-day EMA",
    "wma30": "30-week average", "wma10": "10-week average", "high_52w_ath": "52-week / all-time high",
    "high_52w": "52-week high", "low_52w": "52-week low", "ath": "all-time high", "round": "round number",
    "hvn": "high-volume price node", "poc": "volume point of control", "vah": "value-area high",
    "val": "value-area low", "gap_top": "gap top", "gap_bottom": "gap bottom",
    "avwap_52w_high": "VWAP from the 52-week high", "avwap_52w_low": "VWAP from the 52-week low",
    "avwap_earnings": "VWAP since the last earnings", "avwap_swing": "VWAP from the last major swing",
    "fair_value": "fundamental fair value", "analyst_target": "mean analyst target",
    "structure low": "recent structure low", "measured_move": "measured move",
}

# technical score curves (value -> 0-100, higher is better)
T: dict[str, Curve] = {
    "vs_sma200":   [(-0.20, 0), (-0.05, 25), (0.0, 45), (0.05, 65), (0.15, 85), (0.30, 100)],
    "ma_stack":    [(-0.10, 5), (-0.02, 30), (0.0, 50), (0.03, 70), (0.10, 95)],
    "from_high":   [(-0.50, 0), (-0.30, 20), (-0.15, 48), (-0.07, 70), (-0.02, 90), (0.0, 100)],
    "rsi":         [(20, 15), (35, 35), (50, 60), (60, 85), (70, 80), (80, 55), (90, 35)],
    "roc_6m":      [(-0.30, 0), (-0.10, 25), (0.0, 45), (0.10, 65), (0.30, 90), (0.60, 100)],
    "roc_3m":      [(-0.25, 0), (-0.08, 28), (0.0, 48), (0.08, 68), (0.20, 90), (0.40, 100)],
    "obv_slope":   [(-0.30, 10), (-0.10, 35), (0.0, 50), (0.10, 70), (0.30, 95)],
    "cmf":         [(-0.25, 5), (-0.10, 30), (0.0, 50), (0.10, 72), (0.25, 95)],
    "udvr":        [(0.6, 10), (0.9, 40), (1.0, 50), (1.2, 68), (1.6, 92)],
    "rs_excess":   [(-30.0, 0), (-10.0, 25), (0.0, 50), (10.0, 72), (30.0, 95)],
    "rs_position": [(0.0, 5), (25.0, 30), (50.0, 52), (75.0, 76), (100.0, 98)],
    "atr_pct":     [(1.5, 90), (2.5, 72), (4.0, 50), (6.0, 28), (9.0, 8)],
    "drawdown":    [(-0.50, 5), (-0.30, 30), (-0.15, 58), (-0.05, 82), (0.0, 95)],
    "reward_risk": [(1.0, 25), (1.5, 45), (2.5, 70), (4.0, 90), (6.0, 100)],
    "strength":    [(30.0, 30), (50.0, 55), (70.0, 78), (90.0, 96)],
}
COMPONENT_WEIGHTS = {"trend": 30.0, "momentum": 20.0, "volume": 15.0, "relative_strength": 15.0,
                     "volatility": 8.0, "setup": 12.0}
SCORE_LABELS = [(75, "Strong"), (60, "Constructive"), (45, "Neutral"), (30, "Weak"), (0, "Bearish")]


# ============================================================================================ inputs
def _tr(frame: Optional[pd.DataFrame]) -> Optional[pd.Series]:
    return frame["AdjClose"].astype(float) if frame is not None and len(frame) else None


def _earnings_sessions(company: CompanyData, sessions: pd.DatetimeIndex
                       ) -> tuple[Optional[pd.Timestamp], Optional[pd.Timestamp], list[pd.Timestamp]]:
    """(last reaction session, next release timestamp, all past reaction sessions)."""
    dates = company.earnings_dates
    if dates is None or not len(dates) or not len(sessions):
        return None, None, []
    last_bar = sessions[-1]
    past: list[pd.Timestamp] = []
    future: list[pd.Timestamp] = []
    for stamp in dates.index:
        if pd.isna(stamp):
            continue
        session = reaction_session(stamp, sessions)
        if session is not None and session <= last_bar:
            past.append(session)
        else:
            future.append(stamp)
    return (max(past) if past else None), (min(future) if future else None), sorted(set(past))


def _inputs(company: CompanyData, market: MarketContext, fair_value: Optional[float],
            analyst_target: Optional[float]) -> TechInputs:
    profile = company.profile
    px = company.prices[OHLCV].astype(float)
    benchmark = market.benchmark(profile.market)
    _, sector = market.sector_series(profile.market, profile.sector_key, profile.industry_key)
    vix = market.series.get("^VIX")
    last_session, next_release, _ = _earnings_sessions(company, px.index)
    return TechInputs(
        symbol=company.symbol, px=px, tr_close=company.prices["AdjClose"].astype(float),
        bench_tr=_tr(benchmark), sector_tr=_tr(sector),
        bench_px=benchmark[OHLCV].astype(float) if benchmark is not None else None,
        vix=vix["Close"].astype(float) if vix is not None and len(vix) else None,
        exchange_country="CA" if profile.market == "CA" else "US",
        last_earnings_session=last_session, next_earnings_session=next_release,
        fair_value=fair_value, analyst_target_mean=analyst_target)


# ============================================================================================= score
def _metric(mid: str, name: str, value: Optional[float], unit: str, weight: float, curve: Optional[str],
            formula: str, period: Optional[str] = None, score: Optional[float] = None,
            text: Optional[str] = None, display: Optional[str] = None) -> Metric:
    value = finite(value)
    points = score if score is not None else (curve_score(value, T[curve]) if curve else None)
    tone = None if points is None else ("positive" if points >= 70 else "negative" if points < 40 else "neutral")
    return Metric(id=mid, name=name, value=value, display=display or fmt.by_unit(value, unit), unit=unit, period=period,
                  formula=formula, score=points, weight=weight, interpretation=text, tone=tone,
                  reason=None if (value is not None or display) else "not enough history")


def _component(cid: str, name: str, metrics: list[Metric]) -> Pillar:
    score, coverage = weighted_score([(m.score, m.weight) for m in metrics])
    ok = score is not None and coverage >= 0.4
    summary = "Not enough history to score this."
    ranked = sorted((m for m in metrics if m.score is not None), key=lambda m: (m.score - 50.0) * m.weight)
    if ok and ranked:
        worst, best = ranked[0], ranked[-1]
        if best.score >= 60 and worst.score < 45 and best is not worst:
            summary = (f"Helped by {fmt.lower_first(best.name)} ({best.display}); held back by "
                       f"{fmt.lower_first(worst.name)} ({worst.display}).")
        elif best.score >= 60:
            summary = f"Led by {fmt.lower_first(best.name)} ({best.display})."
        else:
            summary = f"Held back by {fmt.lower_first(worst.name)} ({worst.display})."
    return Pillar(id=cid, name=name, score=score if ok else None, weight=COMPONENT_WEIGHTS[cid],
                  coverage=round(coverage, 3), sufficient=ok, summary=summary, metrics=metrics)


def _direction_score(direction: Optional[str], up: float, flat: float, down: float) -> Optional[float]:
    return {"up": up, "flat": flat, "neutral": flat, "down": down}.get(direction or "")


def _components(result: TechResult, plan: TradePlan, benchmark_name: str) -> list[Pillar]:
    f, last = result.cls.features, result.ind.iloc[-1]
    close = f.get("close")
    sma50, sma200 = finite(f.get("sma50")), finite(f.get("sma200"))
    trend = _component("trend", "Trend", [
        _metric("vs_sma200", "Price vs 200-day average", finite(last.get("ext200_pct")), "pct", 3.0, "vs_sma200",
                "Close / 200-day SMA - 1"),
        _metric("ma_stack", "50-day vs 200-day average", (sma50 / sma200 - 1.0) if sma50 and sma200 else None, "pct",
                2.0, "ma_stack", "50-day SMA / 200-day SMA - 1 (positive = golden-cross alignment)"),
        _metric("slope_200", "200-day average direction", None, "text", 2.0, None, "Slope of the 200-day SMA over a month",
                score=_direction_score(f.get("s200"), 90, 55, 15), display=str(f.get("s200") or fmt.DASH)),
        _metric("slope_50", "50-day average direction", None, "text", 1.5, None, "Slope of the 50-day SMA over two weeks",
                score=_direction_score(f.get("s50"), 85, 50, 15), display=str(f.get("s50") or fmt.DASH)),
        _metric("weekly_trend", "Weekly trend", None, "text", 2.5, None,
                "Weekly close vs 10- and 30-week averages (Weinstein stage)",
                score=_direction_score(result.cls.weekly_trend, 90, 50, 12), display=result.cls.weekly_trend),
        _metric("from_high", "Distance from 52-week high", finite(f.get("dist_hi252")), "pct", 1.5, "from_high",
                "Close / 52-week high - 1"),
    ])
    hist = finite(last.get("macd_hist"))
    line = finite(last.get("macd"))
    macd_score = None if hist is None or line is None else (85.0 if hist > 0 and line > 0 else 62.0 if hist > 0
                                                             else 42.0 if line > 0 else 18.0)
    momentum = _component("momentum", "Momentum", [
        _metric("rsi", "RSI (14)", finite(f.get("rsi14")), "ratio", 2.0, "rsi",
                "Wilder's relative strength index; 50-70 is healthy, above 75 is overbought", "14 days"),
        _metric("macd", "MACD", hist, "ratio", 1.5, None, "MACD line vs signal line and vs zero (12/26/9)",
                score=macd_score,
                display=("above signal, above zero" if (hist or 0) > 0 and (line or 0) > 0 else
                         "above signal, below zero" if (hist or 0) > 0 else
                         "below signal, above zero" if (line or 0) > 0 else "below signal, below zero")
                if hist is not None and line is not None else None),
        _metric("roc_3m", "3-month return", finite(last.get("roc63")), "pct", 1.5, "roc_3m", "Total return over 63 sessions"),
        _metric("roc_6m", "6-month return", finite(last.get("roc126")), "pct", 2.0, "roc_6m", "Total return over 126 sessions"),
        _metric("mom_12_1", "12-1 month momentum", finite(last.get("mom_12_1")), "pct", 1.5, "roc_6m",
                "Return from 12 months ago to 1 month ago (the classic momentum factor)"),
    ])
    volume = _component("volume", "Volume & accumulation", [
        _metric("obv_slope", "On-balance-volume trend", finite(last.get("obv_slope50")), "ratio", 2.0, "obv_slope",
                "50-day change in OBV as a share of the volume traded: positive = accumulation", "50 days"),
        _metric("cmf", "Chaikin money flow", finite(last.get("cmf20")), "ratio", 2.0, "cmf",
                "Volume-weighted position of closes within the daily range", "20 days"),
        _metric("udvr", "Up / down volume ratio", finite(last.get("udvr50")), "x", 1.5, "udvr",
                "Volume on up days / volume on down days", "50 days"),
    ])
    relative = _component("relative_strength", "Relative strength", [
        _metric("rs_excess", f"Excess return vs {benchmark_name}", finite(f.get("rs_excess")), "ratio", 3.0, "rs_excess",
                "Blended 3/6/12-month return minus the benchmark's, in percentage points",
                display=None if f.get("rs_excess") is None else f"{f['rs_excess']:+.1f} pts"),
        _metric("rs_position", "RS line position in its 1-year range", finite(f.get("rs_pos252")), "ratio", 2.0,
                "rs_position", "Where the stock/benchmark ratio sits between its 52-week low (0) and high (100)",
                display=None if f.get("rs_pos252") is None else f"{f['rs_pos252']:.0f} / 100"),
        _metric("rs_sector", "Excess return vs sector", finite(f.get("rs_sector_excess")), "ratio", 2.0, "rs_excess",
                "Blended 3/6/12-month return minus the sector ETF's, in percentage points",
                display=None if f.get("rs_sector_excess") is None else f"{f['rs_sector_excess']:+.1f} pts"),
    ])
    volatility = _component("volatility", "Volatility & drawdown", [
        _metric("atr_pct", "Average daily range (ATR)", finite(f.get("atr_pct")), "ratio", 2.0, "atr_pct",
                "14-day average true range as a percent of price",
                display=None if f.get("atr_pct") is None else f"{f['atr_pct']:.1f}% of price"),
        _metric("drawdown", "Drawdown from 1-year peak", finite(f.get("drawdown252")), "pct", 2.0, "drawdown",
                "Total-return close vs its 52-week peak"),
    ])
    if plan.has_entry:
        entry_strength = next((u.get("strength") for u in result.plan.levels_used if u.get("role") == "entry"), None)
        setup_metrics = [
            _metric("reward_risk", "Reward : risk to the second target", plan.reward_risk, "x", 3.0, "reward_risk",
                    "(TP2 - entry) / (entry - stop)"),
            _metric("entry_strength", "Strength of the entry level", finite(entry_strength), "score", 2.0, "strength",
                    "How many independent methods agree on the support (0-100)"),
        ]
    else:
        downtrend = result.cls.regime in ("downtrend", "breakdown")
        setup_metrics = [_metric("reward_risk", "Actionable setup", None, "text", 3.0, None,
                                 "No entry currently offers acceptable reward for the risk",
                                 score=10.0 if downtrend else 32.0, display="none — wait")]
    setup = _component("setup", "Setup quality", setup_metrics)
    return [trend, momentum, volume, relative, volatility, setup]


# ============================================================================================== plan
def _kinds(sources: list[str]) -> str:
    seen: list[str] = []
    for source in sources:
        label = KIND_LABELS.get(source) or (f"{source[8:]}% retracement".replace("_", ".") if source.startswith("fib_ret_")
                                            else f"Fibonacci extension" if source.startswith("fib_ext_")
                                            else source.replace("_", " "))
        if source.startswith("fib_ret_"):
            digits = source.split("_")[-1]
            label = f"{digits[:2]}.{digits[2:]}% Fibonacci retracement" if len(digits) == 3 else label
        if label not in seen:
            seen.append(label)
    return ", ".join(seen[:4])


def _upper_first(text: str) -> str:
    return text[:1].upper() + text[1:] if text else text


def _used(result: TechResult, role: str) -> Optional[dict[str, Any]]:
    return next((u for u in result.plan.levels_used if u.get("role") == role), None)


RISE_WHY = ("Why there is a second way in: an order that only waits for a dip is never filled in the shares that keep "
            "rising. In a test on 150 large US companies over 2020–2025, the dip price was not reached within a year "
            "in about one plan in four, and those shares were typically a third higher by then. Waiting for the dip or "
            "for this close, whichever came first, did about as well as buying straight away and never ended with "
            "nothing bought.")


def _rise(result: TechResult, currency: str) -> Optional[RisePlan]:
    """The core's "if it rises instead" entry as a plain model (None when the core offers none)."""
    rise = getattr(result.plan, "rise", None)
    if rise is None or not rise.entry or not rise.stop:
        return None
    trigger = next((t.get("price") for t in rise.triggers if t.get("kind") == "close_above"), None) or rise.entry
    basis = next((str(t.get("text")) for t in rise.triggers if t.get("kind") == "close_above"), "")
    money = lambda value: fmt.price(value, currency)           # noqa: E731
    gap = trigger / result.close - 1.0
    text = (f"If the price rises instead of dipping: buy after it closes a day above {money(trigger)} "
            f"({fmt.pct(gap, 1)} above today's {money(result.close)}), at about {money(rise.entry)}. "
            f"Stop {money(rise.stop)}, {fmt.pct(rise.risk_pct, 1)} below that buy. First target {money(rise.tp1)}"
            + (f", {rise.rr1:.1f} times the risk." if rise.rr1 is not None else "."))
    if rise.shares:
        text += f" Size for your settings: {int(rise.shares):,} shares (about {money(rise.shares * rise.entry)})."
    text += " Whichever comes first, the dip or this close, is the one to act on; then cancel the other."
    return RisePlan(trigger=trigger, trigger_pct=gap, basis=basis, entry=rise.entry, stop=rise.stop, stop_pct=rise.risk_pct,
                    tp1=rise.tp1, tp2=rise.tp2, reward_risk=rise.rr1, shares=int(rise.shares) if rise.shares else None,
                    position_value=rise.shares * rise.entry if rise.shares else None, text=text, why=RISE_WHY)


def _plan(result: TechResult, company: CompanyData, settings: ScanSettings, extra_notes: list[str]) -> TradePlan:
    core = result.plan
    currency = company.profile.currency
    action, action_label = ACTION.get(core.entry_type, ("wait", "Wait — no entry yet"))
    setup_label = SETUP_LABELS.get(core.setup, core.setup.replace("_", " ").capitalize())
    price_text = lambda value: fmt.price(value, currency)      # noqa: E731
    flags_text = [FLAG_TEXT[f] for f in dict.fromkeys(list(result.cls.flags) + list(core.flags)) if f in FLAG_TEXT]
    warnings = list(dict.fromkeys(list(core.adjustments) + [t for t in flags_text if "Earnings" in t or "Volatility" in t
                                                            or "risk-off" in t or "gapped" in t or "large move" in t]))
    if any("risk-off" in a for a in core.adjustments):          # the adjustment already says it, with the consequence
        warnings = [w for w in warnings if w in core.adjustments or "risk-off" not in w]
    said = " ".join(warnings)
    rationale = list(core.reasoning) + [t for t in flags_text if t not in warnings
                                        and not ("risk-off" in t and "risk-off" in said)]
    plain_triggers = [plain_trigger(t, price_text) for t in core.triggers if t.get("text")]
    rise = _rise(result, currency)
    waits_for = signals(core.triggers, result.close, price_text)

    atr = finite(result.cls.features.get("atr"))
    if core.entry_type == "limit_pullback" and core.entry and core.stop and atr and atr > 0 \
            and (result.close - core.entry) / atr > evidence.ACTIONABLE_MAX_ATR:
        # The support is real, but it is too far below the market to be an order: say "wait", show the level.
        gap = abs(core.entry / result.close - 1.0)
        zone = f"{price_text(core.buy_zone_low)} – {price_text(core.buy_zone_high)}"
        ladder = "/".join(price_text(v) for v in (core.tp1, core.tp2, core.tp3) if v)
        return TradePlan(
            action="wait", action_label=("Two ways in: a dip to the buy zone, or a close above "
                                         f"{price_text(rise.trigger)}" if rise else
                                         "Wait for a pullback — nothing to buy at today's price"), setup=core.setup,
            setup_label=setup_label, has_entry=False, currency=currency, last_price=result.close,
            rationale=[f"The nearest solid support is {fmt.pct(gap, 1)} below today's price, at {zone}. Buying up here "
                       "would put the stop too far away for the reward on offer.", evidence.FAR_PULLBACK] + rationale + extra_notes,
            triggers=[f"A pullback into {zone}, about {fmt.pct(gap, 1)} below today's price of {price_text(result.close)}. "
                      "If it gets there, run the scan again."] + [str(t.get("text")) for t in core.triggers if t.get("text")],
            triggers_plain=[f"A pullback into {zone}, about {fmt.pct(gap, 1)} below today's price of {price_text(result.close)}. "
                            "If it gets there, run the scan again."],
            management=[f"If the price does reach that zone, the plan would be to buy near {price_text(core.entry)} with a stop at "
                        f"{price_text(core.stop)} and targets {ladder}. Re-run the scan first: levels move."],
            warnings=warnings, if_rises=rise, signals=waits_for,
            ladder=price_ladder(core, "pending", f"Not an order yet: the buy zone is {fmt.pct(gap, 1)} below today's price. "
                                                 "These prices apply only if the share falls that far."))

    if core.entry_type == "wait" or core.entry is None or core.stop is None:
        triggers = [str(t.get("text")) for t in core.triggers if t.get("text")]
        reason = WAIT_REASONS.get(core.wait_reason or "", (core.wait_reason or "").replace("_", " ").capitalize())
        if reason:
            rationale.insert(0, reason if reason.endswith(".") else reason + ".")
        if result.cls.regime in ("downtrend", "breakdown"):
            rationale.append(evidence.DOWNTREND)
        preview = core.preview
        management = []
        if preview is not None and preview.entry and preview.stop:
            targets = "/".join(price_text(v) for v in (preview.tp1, preview.tp2, preview.tp3) if v)
            management.append(f"If the wait condition clears, the plan would be: {ACTION.get(preview.entry_type, ('', 'entry'))[1].lower()} "
                              f"near {price_text(preview.entry)}, stop {price_text(preview.stop)}, targets {targets}. "
                              "Re-run the scan before acting on it.")
        if preview is not None:
            ladder_model = price_ladder(preview, "pending", "Not an order yet: these prices apply once the wait is over.")
        else:
            ladder_model = price_ladder(core.reference, "indicative", _reference_note(core.reference)) if core.reference else None
        return TradePlan(action="wait", action_label="Wait — no entry yet", setup=core.setup, setup_label=setup_label,
                         has_entry=False, currency=currency, last_price=result.close, rationale=rationale + extra_notes,
                         triggers=triggers, invalidation=list(core.invalidation), management=management,
                         warnings=warnings, triggers_plain=plain_triggers, wait_plain=PLAIN_WAIT.get(core.wait_reason or ""),
                         ladder=ladder_model, if_rises=rise, signals=waits_for)

    risk = core.entry - core.stop
    targets: list[Target] = []
    fractions = {"tp1": 1 / 3, "tp2": 1 / 3, "tp3": 1 / 3}
    for label, key, price, reward in (("TP1", "tp1", core.tp1, core.rr1), ("TP2", "tp2", core.tp2, core.rr2),
                                      ("TP3", "tp3", core.tp3, core.rr3)):
        if price is None:
            continue
        used = _used(result, key)
        basis = ""
        if used:
            method = used.get("method")
            sources = _kinds(list(used.get("sources") or []))
            basis = (f"Resistance: {sources}" if method in (None, "resistance") and sources
                     else f"{reward:.1f}× the risk (no nearer resistance qualifies)" if method and "r" in str(method).lower() and reward
                     else sources or str(method or "").replace("_", " "))
        targets.append(Target(label=label, price=price, gain_pct=price / core.entry - 1.0,
                              reward_risk=reward if reward is not None else ((price - core.entry) / risk if risk > 0 else None),
                              basis=basis, sell_fraction=fractions[key]))
    entry_used, stop_used = _used(result, "entry"), _used(result, "stop_structure")
    entry_basis = None
    if entry_used:
        entry_basis = (f"Support zone {price_text(entry_used.get('low'))} – {price_text(entry_used.get('high'))} "
                       f"({_kinds(list(entry_used.get('sources') or []))}; strength {entry_used.get('strength') or 0:.0f}/100)")
    stop_basis = None
    if stop_used:
        stop_basis = (f"Below {_kinds(list(stop_used.get('sources') or []))} at {price_text(stop_used.get('price'))}, "
                      f"with a volatility buffer ({core.stop_atr:.1f} ATR from entry)" if core.stop_atr
                      else f"Below structure at {price_text(stop_used.get('price'))}")
    position = None
    if core.shares:
        cap_text = {"position_cap": "maximum position size (20% of the account)", "adv_cap": "liquidity (1% of daily volume)",
                    "risk": None}.get(core.binding_cap or "", core.binding_cap)
        position = PositionSizing(
            account_size=settings.account_size, risk_pct=settings.risk_pct, risk_amount=core.shares * risk,
            shares=int(core.shares), position_value=core.shares * core.entry,
            position_pct=core.shares * core.entry / settings.account_size if settings.account_size else None,
            capped_by=cap_text,
            notes=([f"Size scaled to {core.size_factor * 100:.0f}% of normal for the conditions above."]
                   if core.size_factor < 1.0 else []) + extra_notes)
    horizon = None
    if core.horizon_sessions_tp1:
        horizon = (f"About {core.horizon_sessions_tp1} sessions to TP1"
                   + (f", {core.horizon_sessions_tp2} to TP2" if core.horizon_sessions_tp2 else "")
                   + (f"; the order is valid for {core.valid_sessions} sessions" if core.valid_sessions else "") + ".")
    if action == "buy_limit_pullback" and core.entry_dist_pct is not None:
        rationale.insert(0, f"Entry is {fmt.pct(abs(core.entry_dist_pct))} below the last price of {price_text(result.close)}: "
                            "the order waits for the pullback instead of chasing.")
    return TradePlan(
        action=action, action_label=action_label, setup=core.setup, setup_label=setup_label, has_entry=True,
        currency=currency, last_price=result.close, entry=core.entry, entry_zone_low=core.buy_zone_low,
        entry_zone_high=core.buy_zone_high, entry_basis=entry_basis, stop=core.stop, stop_pct=core.risk_pct,
        stop_basis=stop_basis, targets=targets, reward_risk=core.rr2 if core.rr2 is not None else core.rr1,
        position=position, horizon=horizon, rationale=rationale, triggers=[str(t.get("text")) for t in core.triggers if t.get("text")],
        invalidation=list(core.invalidation), management=list(core.management), warnings=warnings,
        triggers_plain=plain_triggers, ladder=price_ladder(core, "live"), if_rises=rise, signals=waits_for,
        evidence=list({"buy_limit_pullback": evidence.NEAR_PULLBACK, "buy_stop_breakout": evidence.BREAKOUT}.get(action, evidence.MARKET)))


EXTENDED_MOVE_NOTE = 0.02            # an after-hours / pre-market move this large is always called out


def extended_hours_notes(company: CompanyData, plan: TradePlan) -> list[str]:
    """Warnings when the latest after-hours / pre-market price has moved through the plan's levels.

    The plan is built on regular-session bars (where the volume is); the extended price is thin, but it
    is the best guide to where the stock will open, so the plan is checked against it."""
    quote = company.extended_quote
    if quote is None:
        return []
    currency = company.profile.currency
    where = "in pre-market trading" if quote.session == "pre" else "after hours"
    seen = f"{fmt.price(quote.price, currency)} {where} ({fmt.pct(quote.change_pct, 1, signed=True)} vs the close)"
    if plan.has_entry and plan.entry and plan.stop:
        first_target = plan.targets[0].price if plan.targets else None
        if quote.price <= plan.stop:
            return [f"The shares traded at {seen}, already at or below the stop of {fmt.price(plan.stop, currency)}. "
                    "Do not place this order: run the scan again after the market opens."]
        if first_target and quote.price >= first_target:
            return [f"The shares traded at {seen}, already above the first target of {fmt.price(first_target, currency)}. "
                    "The move may have happened without you: run the scan again after the market opens."]
        if plan.action == "buy_limit_pullback" and quote.price <= plan.entry:
            return [f"The shares traded at {seen}, already down at the buy price of {fmt.price(plan.entry, currency)}. "
                    "The order could fill at the open: check the opening price before you buy."]
        if plan.action == "buy_stop_breakout" and quote.price >= plan.entry:
            return [f"The shares traded at {seen}, already through the breakout price of {fmt.price(plan.entry, currency)}. "
                    "Check the opening price: do not chase a gap far above the entry."]
    if abs(quote.change_pct) >= EXTENDED_MOVE_NOTE:
        return [f"The shares traded at {seen}. The plan's levels come from the regular session: "
                "check where the stock opens before acting."]
    return []


def _levels(result: TechResult) -> list[Level]:
    if result.levels is None:
        return []
    out: list[Level] = []
    for kind, zones in (("resistance", result.levels.resistances), ("support", result.levels.supports)):
        near = [z for z in zones if abs(z.dist_pct) <= LEVEL_WINDOW]
        for zone in sorted(near, key=lambda z: -z.strength)[:MAX_LEVELS_PER_SIDE]:
            sources = [member.kind for member in zone.members]
            out.append(Level(price=round(zone.price, 4), kind=kind, label=_upper_first(_kinds(sources)) or kind.capitalize(),
                             strength=zone.strength, sources=list(dict.fromkeys(sources)), distance_pct=zone.dist_pct,
                             zone_low=zone.low, zone_high=zone.high))
    return sorted(out, key=lambda level: -level.price)


# ============================================================================================ public
def analyze(company: CompanyData, market: MarketContext, *, settings: ScanSettings,
            fundamental: Optional[FundamentalReport] = None, valuation: Optional[ValuationReport] = None,
            risk: Optional[RiskReport] = None, market_summary: Optional[MarketSummary] = None) -> TechnicalReport:
    bars = len(company.prices)
    if bars < DEFAULT.min_bars_any:
        plan = TradePlan(action="wait", action_label="Wait — no entry yet", setup="insufficient_history",
                         setup_label=SETUP_LABELS["insufficient_history"], has_entry=False,
                         currency=company.profile.currency, last_price=company.price,
                         rationale=[f"Only {bars} daily bars of history: at least {DEFAULT.min_bars_any} are needed."],
                         triggers=["More trading history."])
        return TechnicalReport(score=None, label="Not rated", regime="insufficient_history",
                               regime_label=REGIME_LABELS["insufficient_history"],
                               summary="Too little price history for technical analysis.", plan=plan)

    # A fair value we ourselves call unreliable must not become a profit target.
    fair = valuation.fair_value.base if valuation and valuation.fair_value and valuation.fair_value.reliable else None
    target = valuation.analyst_targets.mean if valuation and valuation.analyst_targets else None
    multiplier = risk.sizing_multiplier if risk and risk.sizing_multiplier else 1.0
    notes: list[str] = []
    if multiplier < 1.0 and risk is not None:
        notes.append(f"Risk per trade cut to {multiplier * 100:.0f}% of your setting because the stock's risk is "
                     f"rated {risk.label.lower()}.")
    result = core_analyze(_inputs(company, market, fair, target), DEFAULT, account_size=settings.account_size,
                          risk_pct=settings.risk_pct * multiplier)
    plan = _plan(result, company, settings, notes)
    plan.warnings = extended_hours_notes(company, plan) + plan.warnings
    profile = company.profile
    benchmark_name = "S&P/TSX" if profile.market == "CA" else "S&P 500"
    components = _components(result, plan, benchmark_name)
    score, coverage = weighted_score([(c.score, c.weight) for c in components])
    label = "Not rated" if score is None else next(text for floor, text in SCORE_LABELS if score >= floor)
    regime_label = REGIME_LABELS.get(result.cls.regime, result.cls.regime.replace("_", " ").capitalize())

    flags: list[Flag] = []
    f = result.cls.features
    if f.get("rsi14") is not None and f["rsi14"] >= DEFAULT.rsi_overbought:
        flags.append(Flag(code="overbought", severity="info", title="Overbought",
                          message="RSI is above 75: strong, but entries here usually see a pullback first.",
                          evidence=f"RSI {f['rsi14']:.0f}"))
    if "earnings_blackout" in result.plan.flags:
        flags.append(Flag(code="earnings_blackout", severity="warning", title="Earnings within three sessions",
                          message="No new entry until the report is out.", evidence=None))
    if result.cls.market_regime == "risk_off":
        flags.append(Flag(code="market_risk_off", severity="warning", title="Market is risk-off",
                          message="The broad market is weak: the plan requires more reward for the risk.", evidence=None))

    currency = profile.currency
    if plan.has_entry:
        first = plan.targets[0] if plan.targets else None
        summary = (f"{regime_label}; {plan.setup_label.lower()}. {plan.action_label}: entry {fmt.price(plan.entry, currency)} "
                   f"(buy zone {fmt.price(plan.entry_zone_low, currency)} – {fmt.price(plan.entry_zone_high, currency)}), "
                   f"stop {fmt.price(plan.stop, currency)} ({fmt.pct(plan.stop_pct)} risk)"
                   + (f", TP1 {fmt.price(first.price, currency)}" if first else "")
                   + (f", reward:risk {plan.reward_risk:.1f}:1." if plan.reward_risk else "."))
    else:
        summary = (f"{regime_label}; {plan.setup_label.lower()}. No entry yet"
                   + (f": {plan.triggers[0]}" if plan.triggers else "."))
    return TechnicalReport(
        score=None if score is None else round(score, 1), label=label, regime=result.cls.regime,
        regime_label=regime_label, weekly_trend=result.cls.weekly_trend,
        daily_trend={"up": "up", "down": "down"}.get(str(f.get("s50")), "sideways"), summary=summary,
        components=components, levels=_levels(result), plan=plan, flags=flags,
        notes=[str(n) for n in result.cls.notes])


def _line(series: pd.Series, index: pd.Index) -> list[LinePoint]:
    values = series.reindex(index)
    return [LinePoint(t=str(date.date()), v=round(float(value), 4))
            for date, value in values.items() if value == value and np.isfinite(value)]


def build_chart(company: CompanyData, market: MarketContext, technical: Optional[TechnicalReport] = None, *,
                bars: int = 756) -> ChartData:
    prices = company.prices
    chart = ChartData(symbol=company.symbol, currency=company.profile.currency)
    if not len(prices):
        return chart
    px = prices[OHLCV].astype(float)
    window = px.tail(bars)
    index = window.index
    chart.candles = [Candle(t=str(date.date()), o=round(row.Open, 4), h=round(row.High, 4), l=round(row.Low, 4),
                            c=round(row.Close, 4), v=float(row.Volume) if row.Volume == row.Volume else 0.0)
                     for date, row in window.iterrows()]
    close = px["Close"]
    for name, series in (("SMA 20", I.sma(close, 20)), ("SMA 50", I.sma(close, 50)), ("SMA 200", I.sma(close, 200)),
                         ("EMA 21", I.ema(close, 21))):
        points = _line(series, index)
        if points:
            chart.overlays[name] = points
    if len(px) >= 30:
        rsi = _line(I.rsi(close, 14), index)
        if rsi:
            chart.panes["RSI 14"] = {"RSI": rsi}
        macd = I.macd(close)
        lines = {label: _line(macd[column], index) for label, column in
                 (("MACD", "macd"), ("Signal", "macd_signal"), ("Histogram", "macd_hist"))}
        if all(lines.values()):
            chart.panes["MACD"] = lines
    benchmark = market.benchmark(company.profile.market)
    if benchmark is not None and len(benchmark):
        ratio = (prices["AdjClose"].astype(float) / benchmark["AdjClose"].astype(float).reindex(prices.index).ffill())
        ratio = ratio.reindex(index).dropna()
        if len(ratio) >= 20 and ratio.iloc[0] > 0:
            name = "S&P/TSX" if company.profile.market == "CA" else "S&P 500"
            chart.panes[f"Relative strength vs {name}"] = {"RS": _line(100.0 * ratio / ratio.iloc[0], index)}

    start = index[0]
    _, _, sessions = _earnings_sessions(company, px.index)
    for session in sessions:
        if session >= start:
            chart.markers.append(ChartMarker(t=str(session.date()), kind="earnings", label="E"))
    for date, ratio in company.splits.items():
        if date >= start:
            chart.markers.append(ChartMarker(t=str(pd.Timestamp(date).date()), kind="split", label=f"Split {ratio:g}:1"))
    chart.markers.sort(key=lambda marker: marker.t)
    return chart
