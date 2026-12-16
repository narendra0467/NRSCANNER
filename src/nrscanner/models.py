"""Result contracts: everything the engine returns, the API serialises and the dashboard renders.

Single source of truth for the *shape* of a scan. Rules:

* All models are JSON-safe. Optional numbers use ``Num``: None / NaN / inf all become ``None``.
* Scores are 0-100, higher = better / more attractive. The one deliberate exception is
  ``RiskReport.risk_score`` (higher = riskier) — it is named so it cannot be mistaken.
* Fractions stay fractions in ``value`` (0.234, not 23.4); ``display`` carries the human string ("23.4%").
* Money per share and price levels are in the listing's **trading currency**; statement aggregates are
  in the **financial (reporting) currency** — every model that holds money says which.
* Identifiers (``id``, ``code``, ``setup``, ``action``, ``rating`` ...) are stable snake_case strings for
  code; each has a human ``*_label`` / ``name`` next to it for display. The UI never prettifies ids.
* Modules may add optional fields to their own models; existing fields are never renamed or removed.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any, Literal, Optional

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from nrscanner.datatypes import finite

Num = Annotated[Optional[float], BeforeValidator(finite)]
Severity = Literal["info", "warning", "critical"]
Tone = Literal["positive", "neutral", "negative"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", ser_json_inf_nan="null")


# =========================================================================================== shared
class Flag(Model):
    """A red (or amber) flag. Fundamental flags may subtract points or cap the score."""

    code: str                              # e.g. "negative_equity"
    severity: Severity
    title: str                             # short: "Negative shareholders' equity"
    message: str                           # one sentence a PM would write
    evidence: Optional[str] = None         # the numbers that triggered it: "Equity -$1.2B (MRQ)"
    pillar: Optional[str] = None           # pillar id it relates to, if any
    penalty: float = 0.0                   # points subtracted from the fundamental score
    cap: Optional[float] = None            # the fundamental score cannot exceed this while active


class Metric(Model):
    """One number with its provenance. Used for fundamentals, valuation inputs, indicators and risk."""

    id: str
    name: str
    value: Num = None                      # raw value in ``unit`` (fractions stay fractions)
    display: str = "—"                     # formatted for humans: "23.4%", "2.1x", "$4.2B", "38 days"
    unit: str = "ratio"                    # pct | x | ratio | money | per_share | count | days | score | text
    period: Optional[str] = None           # "TTM", "MRQ", "FY2025", "3y CAGR", "14d", ...
    formula: Optional[str] = None          # in words: "Operating income / revenue"
    score: Num = None                      # 0-100 sub-score; None = not scored or not available
    weight: float = 0.0                    # weight inside its pillar / component (0 = informational)
    interpretation: Optional[str] = None   # one plain-English line about THIS value
    reason: Optional[str] = None           # why ``value`` is None ("negative equity", "no quarterly data")
    tone: Optional[Tone] = None            # UI colouring hint; derive from score when omitted
    context: dict[str, Any] = Field(default_factory=dict)   # optional comparatives (peer_median, ...)


class Pillar(Model):
    """A weighted group of metrics with its own 0-100 score (fundamental pillar or technical component)."""

    id: str
    name: str
    score: Num = None                      # None when ``sufficient`` is False
    weight: float = 0.0                    # nominal weight in percent (all pillars sum to 100)
    effective_weight: float = 0.0          # weight actually used after redistributing insufficient pillars
    coverage: float = 0.0                  # 0..1 share of metric weight that was available
    sufficient: bool = True                # False = too little data to score this pillar
    summary: Optional[str] = None          # one line: what drove the score
    metrics: list[Metric] = Field(default_factory=list)


class CompositeCheck(Model):
    name: str
    passed: Optional[bool] = None
    value: Num = None
    detail: Optional[str] = None


class CompositeScore(Model):
    """Forensic / composite model: Piotroski F, Altman Z, Beneish M, accruals, ..."""

    id: str
    name: str
    applicable: bool = True
    value: Num = None
    display: str = "—"
    scale: Optional[str] = None            # "0-9", "> 2.99 safe, < 1.81 distress"
    zone: Optional[str] = None             # "strong" | "neutral" | "weak" | "safe" | "grey" | "distress" ...
    tone: Optional[Tone] = None
    interpretation: Optional[str] = None
    reason: Optional[str] = None           # why not applicable / not computable
    checks: list[CompositeCheck] = Field(default_factory=list)


# ====================================================================================== fundamentals
class PeriodRow(Model):
    """One fiscal period of headline financials (financial currency) for tables and charts."""

    label: str                             # "FY2025", "Q3 2026", "TTM"
    end_date: Optional[date] = None
    revenue: Num = None
    gross_profit: Num = None
    operating_income: Num = None
    net_income: Num = None
    eps_diluted: Num = None                # financial currency per share
    ebitda: Num = None
    operating_cash_flow: Num = None
    free_cash_flow: Num = None
    shares_diluted: Num = None
    total_debt: Num = None
    cash: Num = None
    equity: Num = None
    gross_margin: Num = None               # fractions
    operating_margin: Num = None
    net_margin: Num = None


class FinancialHistory(Model):
    currency: str                          # the financial (reporting) currency of every money field
    annual: list[PeriodRow] = Field(default_factory=list)       # oldest -> newest
    quarterly: list[PeriodRow] = Field(default_factory=list)    # oldest -> newest
    ttm: Optional[PeriodRow] = None
    ttm_basis: Optional[str] = None        # "sum of last 4 quarters" | "latest fiscal year (quarterly gap)"


class FundamentalReport(Model):
    template: str                          # scoring template id: general, bank, insurer, reit, ...
    template_label: str
    overlays: list[str] = Field(default_factory=list)   # e.g. ["unprofitable_growth"]
    score: float                           # FINAL 0-100, after red-flag penalties and caps
    base_score: Num = None                 # weighted pillars before penalties / caps
    grade: str                             # "A+", "A", "A-", "B+", ...
    gate_threshold: float = 70.0
    passed_gate: bool = False              # score > gate_threshold  -> technical analysis runs
    confidence: float = 0.0                # 0-100: how much to trust the score (coverage, freshness)
    coverage: float = 0.0                  # 0..1 weighted data coverage across pillars
    pillars: list[Pillar] = Field(default_factory=list)          # includes the Valuation pillar
    composites: list[CompositeScore] = Field(default_factory=list)
    flags: list[Flag] = Field(default_factory=list)
    strengths: list[str] = Field(default_factory=list)
    weaknesses: list[str] = Field(default_factory=list)
    bull_case: list[str] = Field(default_factory=list)
    bear_case: list[str] = Field(default_factory=list)
    summary: str = ""
    key_figures: list[Metric] = Field(default_factory=list)      # headline numbers for the top of the card
    history: Optional[FinancialHistory] = None
    notes: list[str] = Field(default_factory=list)               # methodology notes specific to this company


# ========================================================================================= valuation
class MultipleRow(Model):
    """One valuation multiple seen through every lens."""

    id: str
    name: str
    value: Num = None
    display: str = "—"
    formula: Optional[str] = None
    period: Optional[str] = None
    lower_is_cheaper: bool = True
    industry_median: Num = None
    industry_percentile: Num = None        # 0..1 position inside the industry (0 = cheapest)
    peer_median: Num = None                # median of the analysed peers
    history_median: Num = None             # the company's own multi-year median
    history_percentile: Num = None         # 0..1 position inside its own history (0 = cheapest)
    score: Num = None
    weight: float = 0.0
    interpretation: Optional[str] = None
    reason: Optional[str] = None


class ValuationLens(Model):
    id: str                                # absolute | industry | history | intrinsic | ...
    name: str
    score: Num = None
    weight: float = 0.0
    coverage: float = 0.0
    summary: Optional[str] = None


class ValuationModelResult(Model):
    """One intrinsic-value model (DCF, residual income, DDM, FFO multiple, EPV, ...)."""

    id: str
    name: str
    applicable: bool = True
    reason: Optional[str] = None           # why it refused to run
    fair_value: Num = None                 # per share, trading currency
    low: Num = None
    high: Num = None
    upside_pct: Num = None                 # fraction vs current price
    weight: float = 0.0                    # weight in the fair-value blend (0..1)
    inputs: list[Metric] = Field(default_factory=list)   # every assumption, displayed
    notes: list[str] = Field(default_factory=list)


class FairValue(Model):
    currency: str                          # trading currency
    price: Num = None
    bear: Num = None
    base: Num = None
    bull: Num = None
    upside_pct: Num = None                 # (base - price) / price, fraction
    margin_of_safety: Num = None           # (base - price) / base, fraction (negative = trading above)
    confidence: Optional[str] = None       # "high" | "medium" | "low" | "very low" (model agreement)
    reliable: bool = True                  # False = the models do not fit this company: do not quote ``base``
    note: Optional[str] = None


class CostOfCapital(Model):
    risk_free: Num = None
    risk_free_source: Optional[str] = None
    equity_risk_premium: Num = None
    beta_raw: Num = None
    beta_used: Num = None
    cost_of_equity: Num = None
    cost_of_debt_pre_tax: Num = None
    tax_rate: Num = None
    weight_equity: Num = None
    weight_debt: Num = None
    wacc: Num = None
    notes: list[str] = Field(default_factory=list)


class ReverseDcf(Model):
    """What growth the current price already assumes."""

    implied_growth: Num = None             # annual fraction over ``years``
    years: Optional[int] = None
    reference_growth: Num = None           # what the company has delivered / analysts expect
    assessment: Optional[str] = None       # "undemanding" | "reasonable" | "demanding" | "extreme"
    interpretation: Optional[str] = None


class AnalystTargets(Model):
    currency: str
    mean: Num = None
    median: Num = None
    low: Num = None
    high: Num = None
    analysts: Optional[int] = None
    upside_pct: Num = None                 # mean vs price, fraction
    recommendation: Optional[str] = None   # "strong_buy" | "buy" | "hold" | ...
    recommendation_mean: Num = None        # 1 = strong buy .. 5 = sell


class ValuationReport(Model):
    score: Num = None                      # the Valuation pillar score consumed by the fundamental engine
    label: str = "Not rated"               # "Deeply undervalued" ... "Fairly valued" ... "Very expensive"
    coverage: float = 0.0
    summary: str = ""
    lenses: list[ValuationLens] = Field(default_factory=list)
    multiples: list[MultipleRow] = Field(default_factory=list)
    models: list[ValuationModelResult] = Field(default_factory=list)
    fair_value: Optional[FairValue] = None
    cost_of_capital: Optional[CostOfCapital] = None
    reverse_dcf: Optional[ReverseDcf] = None
    analyst_targets: Optional[AnalystTargets] = None
    flags: list[Flag] = Field(default_factory=list)              # e.g. value-trap warning
    notes: list[str] = Field(default_factory=list)


# ========================================================================================= technical
class Level(Model):
    """A support / resistance level (trading currency)."""

    price: float
    kind: Literal["support", "resistance"]
    label: str                             # "50-day SMA", "Swing low cluster (4 touches)", "0.618 retracement"
    strength: Num = None                   # 0-100
    sources: list[str] = Field(default_factory=list)   # every method that found this level
    distance_pct: Num = None               # (level - price) / price, fraction, signed
    zone_low: Num = None
    zone_high: Num = None


class Target(Model):
    label: str                             # "TP1", "TP2", "TP3"
    price: float
    gain_pct: Num = None                   # vs entry, fraction
    reward_risk: Num = None                # (target - entry) / (entry - stop)
    basis: str = ""                        # why this price
    sell_fraction: Num = None              # suggested share of the position to sell here (0..1)


class PositionSizing(Model):
    account_size: float
    risk_pct: float                        # fraction of the account risked on the trade (0.01 = 1%)
    risk_amount: Num = None                # account currency
    shares: Optional[int] = None
    position_value: Num = None
    position_pct: Num = None               # of the account, fraction
    capped_by: Optional[str] = None        # "max position size" | "liquidity" | None
    notes: list[str] = Field(default_factory=list)


class PriceLadder(Model):
    """The prices that matter for buying, getting out and taking profit (trading currency).

    ``live``        the order of an actionable plan;
    ``pending``     a valid plan that waits for a condition (the price reaching the buy zone, earnings passing);
    ``indicative``  no valid plan: where the buy zone, stop and targets would sit at the nearest support, with
                    ``note`` saying which rule keeps it from being a trade. Information, never an order."""

    status: Literal["live", "pending", "indicative"] = "indicative"
    buy_low: Num = None                    # buy zone (support)
    buy_high: Num = None                   # do not pay more than this
    buy: Num = None                        # the single best buy price
    stop: Num = None
    stop_pct: Num = None                   # (buy - stop) / buy, fraction
    targets: list[Target] = Field(default_factory=list)
    reward_risk: Num = None                # to the first target
    note: Optional[str] = None             # plain words: why this is not (yet) an order


class RisePlan(Model):
    """The other way in: what to do if the price rises instead of coming back to the buy zone."""

    trigger: Num = None                    # buy only after a daily close above this price
    trigger_pct: Num = None                # how far above the last price that is
    basis: str = ""                        # which level it is
    entry: Num = None
    stop: Num = None
    stop_pct: Num = None
    tp1: Num = None
    tp2: Num = None
    reward_risk: Num = None                # to the first target
    shares: Optional[int] = None
    position_value: Num = None
    text: str = ""                         # the whole thing in one plain paragraph
    why: str = ""                          # why a second way in exists at all


class PriceSignal(Model):
    """A price the chart is waiting for, with the plain words for it."""
    kind: str                              # reclaim | close_above | breakout_confirmation | pullback_to | capitulation
    price: float
    label: str = ""                        # "its 50-day average"
    text: str = ""                         # the whole condition in everyday words


class TradePlan(Model):
    """The actionable output. When ``has_entry`` is False the plan is "wait" and ``triggers`` say for what."""

    action: str                            # buy_limit_pullback | buy_stop_breakout | buy_now | wait | avoid
    action_label: str                      # "Buy on pullback (limit order)"
    setup: str                             # setup id from the classification table
    setup_label: str
    has_entry: bool = False
    currency: str = "USD"
    last_price: Num = None
    entry: Num = None                      # the single ideal entry price
    entry_zone_low: Num = None             # acceptable buy zone
    entry_zone_high: Num = None
    entry_basis: Optional[str] = None      # which levels define the entry
    stop: Num = None
    stop_pct: Num = None                   # (entry - stop) / entry, fraction
    stop_basis: Optional[str] = None
    targets: list[Target] = Field(default_factory=list)          # TP1, TP2, TP3 in ascending order
    reward_risk: Num = None                # headline reward:risk (to TP2 unless stated in ``rationale``)
    position: Optional[PositionSizing] = None
    horizon: Optional[str] = None          # "2-6 weeks (swing)" ...
    rationale: list[str] = Field(default_factory=list)           # why this plan
    triggers: list[str] = Field(default_factory=list)            # conditions that activate a "wait" plan
    invalidation: list[str] = Field(default_factory=list)        # what kills the idea
    management: list[str] = Field(default_factory=list)          # partial profits, trailing stop rules
    warnings: list[str] = Field(default_factory=list)            # earnings in N days, gap today, risk-off ...
    evidence: list[str] = Field(default_factory=list)            # what the backtest says about plans like this
    triggers_plain: list[str] = Field(default_factory=list)      # the same triggers in everyday words
    wait_plain: Optional[str] = None                             # why the plan says wait, in everyday words
    ladder: Optional[PriceLadder] = None                         # buy zone / stop / targets, live or to watch
    if_rises: Optional[RisePlan] = None                          # the second way in, when the price runs instead of dipping
    signals: list[PriceSignal] = Field(default_factory=list)     # the wait conditions that have a price, nearest first


class TechnicalReport(Model):
    score: Num = None                      # 0-100 technical score
    label: str = "Not rated"
    regime: str = "unknown"                # stock regime id
    regime_label: str = "Unknown"
    weekly_trend: Optional[str] = None     # "up" | "sideways" | "down"
    daily_trend: Optional[str] = None
    summary: str = ""
    components: list[Pillar] = Field(default_factory=list)       # trend, momentum, volume, RS, volatility, setup
    levels: list[Level] = Field(default_factory=list)            # sorted by price, descending
    plan: Optional[TradePlan] = None
    flags: list[Flag] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class Candle(Model):
    t: str                                 # "YYYY-MM-DD"
    o: float
    h: float
    l: float                               # noqa: E741
    c: float
    v: float = 0.0


class LinePoint(Model):
    t: str
    v: float


class ChartMarker(Model):
    t: str
    kind: str                              # "earnings" | "dividend" | "split" | "gap"
    label: str


class ChartData(Model):
    """Price chart payload — always present, whether or not the technical gate was passed."""

    symbol: str
    currency: str
    candles: list[Candle] = Field(default_factory=list)                    # daily, oldest first
    overlays: dict[str, list[LinePoint]] = Field(default_factory=dict)     # "SMA 50", "SMA 200", "EMA 21" ...
    panes: dict[str, dict[str, list[LinePoint]]] = Field(default_factory=dict)
    # panes example: {"RSI 14": {"RSI": [...]}, "MACD": {"MACD": [...], "Signal": [...], "Histogram": [...]},
    #                 "Relative strength vs S&P 500": {"RS": [...]}}
    markers: list[ChartMarker] = Field(default_factory=list)


# ============================================================================================== risk
class RiskReport(Model):
    risk_score: Num = None                 # 0-100, HIGHER = RISKIER
    label: str = "Not rated"               # "Low" | "Moderate" | "Elevated" | "High" | "Extreme"
    summary: str = ""
    metrics: list[Metric] = Field(default_factory=list)   # volatility, beta, max drawdown, liquidity, ...
    flags: list[Flag] = Field(default_factory=list)
    sizing_multiplier: Num = None          # factor applied to the position size because of risk (<= 1)


# ============================================================================== company / per stock
class CompanyCard(Model):
    symbol: str
    name: str
    exchange: str
    exchange_name: Optional[str] = None
    market: str                            # "US" | "CA"
    country: Optional[str] = None
    currency: str                          # trading currency
    financial_currency: str
    sector: Optional[str] = None
    industry: Optional[str] = None
    summary: Optional[str] = None
    website: Optional[str] = None
    employees: Optional[int] = None
    price: Num = None
    previous_close: Num = None
    change_pct: Num = None                 # fraction, vs previous close
    extended_price: Num = None             # latest pre-market / after-hours trade (US listings)
    extended_change_pct: Num = None        # vs the regular close above, fraction
    extended_session: Optional[str] = None  # "After hours" | "Pre-market"
    extended_time: Optional[str] = None    # "Nov 13, 7:59 PM EST"
    market_cap: Num = None                 # trading currency
    market_cap_usd: Num = None             # for cross-currency comparison
    fifty_two_week_low: Num = None
    fifty_two_week_high: Num = None
    avg_volume: Num = None                 # shares / day (3 month)
    avg_dollar_volume: Num = None          # trading currency / day
    beta: Num = None
    dividend_yield: Num = None             # fraction
    next_earnings_date: Optional[date] = None
    last_earnings_date: Optional[date] = None
    price_as_of: Optional[str] = None      # date of the last bar
    is_target: bool = False
    peer_reason: Optional[str] = None      # why this company was chosen as a competitor


class StockVerdict(Model):
    rating: str                            # strong_buy_candidate | buy_on_pullback | watchlist | hold | avoid ...
    rating_label: str
    tone: Tone = "neutral"
    conviction: Num = None                 # 0-100
    composite: Num = None                  # the ranking composite
    rank: Optional[int] = None             # 1 = best of the scan
    headline: str = ""                     # one sentence
    reasons: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    watch: list[str] = Field(default_factory=list)       # what would change the view


class NewsItem(Model):
    title: str
    publisher: Optional[str] = None
    published: Optional[str] = None
    url: Optional[str] = None


class DataQuality(Model):
    confidence: float = 0.0                # 0-100
    label: str = "Unknown"                 # "High" | "Medium" | "Low"
    missing: list[str] = Field(default_factory=list)      # datasets Yahoo did not return
    notes: list[str] = Field(default_factory=list)


# ============================================================================================= trust
CheckStatus = Literal["pass", "warn", "fail", "skip"]
GateState = Literal["clear_pass", "borderline_pass", "borderline_fail", "clear_fail"]


class TrustCheck(Model):
    """One verification of the data behind a scan, in words a beginner can read."""

    id: str
    group: Literal["official", "internal", "freshness"]
    title: str                             # "Sales last year match the official filing"
    status: CheckStatus = "skip"
    detail: str = ""                       # one sentence with the numbers
    ours: Optional[str] = None             # the figure the scanner used (Yahoo)
    reference: Optional[str] = None        # the figure it was checked against
    critical: bool = False                 # a failure here means the answer must not be acted on


class OfficialSource(Model):
    """Where the cross-check figures came from."""

    name: str = "SEC EDGAR"                # the regulator's public database of company filings
    available: bool = False
    reason: Optional[str] = None           # why no cross-check was possible
    entity: Optional[str] = None           # the filer's name as registered
    form: Optional[str] = None             # "10-K"
    filed: Optional[str] = None            # date the annual report was filed
    period: Optional[str] = None           # fiscal year end that was compared
    url: Optional[str] = None              # where a person can open the filings


class ScoreRange(Model):
    """How much the score moves under ordinary noise, and what that does to the pass / fail decision."""

    score: float
    low: float
    high: float
    gate: float = 70.0
    state: GateState = "clear_fail"
    price_move: Num = None                 # the typical one-month price move used, fraction
    reported_only: Num = None              # the score using reported figures only (no analyst forecasts)
    forecast_dependent: bool = False       # True when the pass exists only because of analyst forecasts
    text: str = ""                         # "77 out of 100, and it stays between 75 and 79 ..."
    drivers: list[str] = Field(default_factory=list)


class SecondOpinion(Model):
    """What professional analysts think, set against the scanner's own answer."""

    available: bool = False
    stance: Literal["agree", "disagree", "mixed", "none"] = "none"
    analysts: Optional[int] = None
    target: Num = None                     # mean 12-month price target, trading currency
    upside_pct: Num = None                 # target vs price, fraction
    rating: Optional[str] = None           # "buy" | "hold" | "sell" in plain words
    text: str = ""


class PriorScan(Model):
    date: str                              # "2026-11-16"
    price: Num = None
    score: Num = None
    answer: str = ""                       # the one-line answer given that day


class ScanHistory(Model):
    """Earlier scans of the same company from the local track-record ledger."""

    count: int = 0
    prior: list[PriorScan] = Field(default_factory=list)      # newest first, at most 5
    text: str = ""                         # "You last scanned this on ...: score 76, price $510. Since then ..."


class TrustPoint(Model):
    """One line of the 'how much can you trust this' checklist."""

    id: str                                # data | score | opinion | record
    question: str                          # "Are the numbers right?"
    answer: str                            # short: "Yes — 9 of 9 checks passed"
    tone: Tone = "neutral"
    text: str = ""                         # one or two plain sentences


class TrustReport(Model):
    level: Literal["high", "medium", "low", "blocked"] = "low"
    label: str = "Low"                     # "High" | "Medium" | "Low" | "Do not rely on this"
    headline: str = ""                     # one plain sentence
    points: list[TrustPoint] = Field(default_factory=list)
    checks: list[TrustCheck] = Field(default_factory=list)
    checks_passed: int = 0
    checks_run: int = 0                    # excludes skipped checks
    official: OfficialSource = Field(default_factory=OfficialSource)
    score_range: Optional[ScoreRange] = None
    second_opinion: Optional[SecondOpinion] = None
    history: Optional[ScanHistory] = None
    blocking: bool = False                 # the data failed a critical check: no buy answer is given
    blocking_reason: Optional[str] = None


class RecordGroup(Model):
    """Graded outcome of one kind of call in the track record."""

    id: str                                # passed | failed | plans
    label: str                             # "Companies that passed the quality check"
    calls: int = 0                         # graded calls in the group
    avg_return: Num = None                 # mean price return since the call, fraction
    avg_market: Num = None                 # mean return of the market index over the same days
    avg_excess: Num = None                 # avg_return - avg_market
    beat_market: Num = None                # share of calls that beat the index, 0..1
    text: str = ""


class RecordCall(Model):
    date: str
    symbol: str
    name: str = ""
    score: Num = None
    passed: bool = False
    answer: str = ""
    price: Num = None
    currency: str = "USD"
    days: Optional[int] = None             # calendar days since the call
    price_now: Num = None
    stock_return: Num = None
    market_return: Num = None
    excess: Num = None
    plan: Optional[str] = None             # "filled, target reached" | "filled, stopped out" | "never filled" | "open"
    graded: bool = False                   # old enough to count


class TrackRecord(Model):
    """What happened after the scanner's own past calls. Built from the local ledger."""

    calls: int = 0                         # every recorded call
    graded: int = 0                        # calls old enough to grade
    since: Optional[str] = None
    min_days: int = 30
    headline: str = ""
    groups: list[RecordGroup] = Field(default_factory=list)
    recent: list[RecordCall] = Field(default_factory=list)      # newest first
    notes: list[str] = Field(default_factory=list)


class EntryRow(Model):
    """One price in the entry-price box."""
    kind: str                              # buy | stop | target | signal | support
    label: str                             # "Buy on a dip to"
    price: str                             # "$102.42"
    note: str = ""


class EntryPrice(Model):
    """Where to buy one stock, whatever its score: the plan's entry when it has one, otherwise the price a buyer
    would use, with plain words on why the scanner itself says wait or does not recommend it."""
    state: Literal["buy", "wait", "below_bar", "none"] = "none"
    headline: str = ""                     # "Entry price $102.42"
    price: Num = None                      # the entry price itself (trading currency)
    currency: str = "USD"
    status: str = ""                       # what the scanner itself says about buying, and why
    tone: Tone = "neutral"
    rows: list[EntryRow] = Field(default_factory=list)


class StockAnalysis(Model):
    company: CompanyCard
    fundamental: FundamentalReport
    valuation: ValuationReport
    technical: Optional[TechnicalReport] = None
    technical_status: Literal["analysed", "forced", "gated", "unavailable"] = "gated"   # forced: run below the bar
    technical_note: Optional[str] = None   # "Fundamental score 58.2 is not above 70: chart prices for information only."
    risk: RiskReport = Field(default_factory=RiskReport)
    verdict: StockVerdict = Field(default_factory=lambda: StockVerdict(rating="unrated", rating_label="Not rated"))
    chart: Optional[ChartData] = None
    news: list[NewsItem] = Field(default_factory=list)
    data_quality: DataQuality = Field(default_factory=DataQuality)
    warnings: list[str] = Field(default_factory=list)
    trust: Optional[TrustReport] = None    # verification of this analysis (None only if the trust stage failed)
    entry: Optional[EntryPrice] = None     # the entry price, shown for every stock whatever its score


# ========================================================================== comparison / scan level
class ComparisonRow(Model):
    id: str
    name: str
    group: str                             # "Scores" | "Valuation" | "Profitability" | "Growth" | ...
    higher_is_better: Optional[bool] = None   # None = informational, no best/worst
    values: dict[str, Num] = Field(default_factory=dict)     # symbol -> value
    displays: dict[str, str] = Field(default_factory=dict)   # symbol -> formatted
    best: list[str] = Field(default_factory=list)            # symbols with the best value
    worst: list[str] = Field(default_factory=list)
    note: Optional[str] = None


class Comparison(Model):
    symbols: list[str] = Field(default_factory=list)         # target first
    rows: list[ComparisonRow] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class RankEntry(Model):
    symbol: str
    name: str
    rank: int
    composite: Num = None
    components: dict[str, Num] = Field(default_factory=dict)   # fundamental, valuation, technical, risk ...
    rating: str = ""
    rating_label: str = ""
    one_liner: str = ""
    is_target: bool = False


class FinalVerdict(Model):
    winner: Optional[str] = None           # symbol of the best pick; None = none of them
    winner_name: Optional[str] = None
    winner_is_target: bool = False
    none_qualify: bool = False
    headline: str = ""
    narrative: str = ""                    # why the winner wins
    head_to_head: Optional[str] = None     # searched ticker vs winner when they differ
    ranking: list[RankEntry] = Field(default_factory=list)
    what_would_change: list[str] = Field(default_factory=list)
    key_risks: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)


class PeerSelection(Model):
    symbol: str
    name: str
    reason: str
    score: Num = None
    signals: dict[str, Any] = Field(default_factory=dict)


class MarketBenchmark(Model):
    market: str                            # "US" | "CA"
    symbol: str
    name: str
    last: Num = None
    trend: Optional[str] = None            # "uptrend" | "sideways" | "downtrend"
    above_200d: Optional[bool] = None
    return_1m: Num = None
    return_3m: Num = None
    return_1y: Num = None
    drawdown: Num = None                   # from 52-week high, fraction (negative)


class MarketSummary(Model):
    regime: str = "unknown"                # risk_on | neutral | cautious | risk_off
    regime_label: str = "Unknown"
    tone: Tone = "neutral"
    summary: str = ""
    benchmarks: list[MarketBenchmark] = Field(default_factory=list)
    vix: Num = None
    vix_label: Optional[str] = None
    risk_free_us: Num = None
    risk_free_ca: Num = None
    usdcad: Num = None
    sizing_multiplier: Num = None          # factor applied to position sizes because of the regime
    notes: list[str] = Field(default_factory=list)


class SymbolSuggestion(Model):
    symbol: str
    name: Optional[str] = None
    exchange: Optional[str] = None
    market: Optional[str] = None
    note: Optional[str] = None


class Resolution(Model):
    query: str                             # what the user typed
    symbol: str                            # the Yahoo symbol that was analysed
    note: Optional[str] = None             # "Interpreted BRK.B as BRK-B"
    alternatives: list[SymbolSuggestion] = Field(default_factory=list)   # e.g. the other listing


class ScanSettings(Model):
    gate_threshold: float = 70.0
    force_technicals: bool = False         # kept for old links and scripts: the chart plan now runs for every stock
    account_size: float = 100_000.0
    risk_pct: float = 0.01
    peers: int = 3


# ============================================================================ plain-English report
class PlainRating(Model):
    """One line of the beginner's report card."""

    question: str                          # "Does it make good money?"
    rating: str                            # Excellent | Good | Fair | Weak | Poor | Not rated
    tone: Tone = "neutral"
    score: Num = None
    explanation: str = ""                  # one or two plain sentences


class PlainStep(Model):
    title: str                             # "Buy price"
    text: str


class PlainPeer(Model):
    symbol: str
    name: str
    score: Num = None
    grade: str = ""
    passed: bool = False
    price_view: str = ""                   # "Looks cheap" | "About fair" | "Expensive" ...
    one_liner: str = ""
    is_target: bool = False
    borderline: bool = False               # the score sits on the pass mark: a small price move could flip it
    reliable: bool = True                  # False when the data behind the score failed a critical check


class PlainTerm(Model):
    term: str
    meaning: str


class PlainLevel(Model):
    """One row of the "key prices" table in the beginner's report."""

    kind: str                              # now | buy | limit | stop | target | support | resistance
    label: str                             # "Stop-loss (sell if it falls to)"
    price: str                             # "$679.19 – $700.00"
    note: str = ""                         # what it means, in everyday words
    tone: Tone = "neutral"


class PlainReport(Model):
    """The whole scan retold for someone new to investing. Built from the ScanResult; adds no new numbers."""

    symbol: str
    name: str
    date: str                              # "November 16, 2026"
    price_text: str                        # "$523.88"
    extended_text: Optional[str] = None    # "After hours: $521.20 (-2.4%), Nov 13, 7:59 PM EST"
    answer: str                            # the headline: "Yes — a buy, at the right price"
    answer_tone: Tone = "neutral"
    answer_reason: str = ""
    score: float = 0.0
    grade: str = ""
    gate: float = 70.0
    passed: bool = False
    score_text: str = ""
    what_it_does: Optional[str] = None
    report_card: list[PlainRating] = Field(default_factory=list)
    price_check: str = ""
    price_tone: Tone = "neutral"
    good: list[str] = Field(default_factory=list)
    watch_out: list[str] = Field(default_factory=list)
    plan_title: str = ""
    plan_tone: Tone = "neutral"
    plan_intro: str = ""
    plan_steps: list[PlainStep] = Field(default_factory=list)
    peers: list[PlainPeer] = Field(default_factory=list)
    best_pick: str = ""
    glossary: list[PlainTerm] = Field(default_factory=list)
    disclaimer: str = ""
    # ---- key prices: where to buy, where to stop, where to take profit
    levels_title: str = ""                 # "Key prices for this plan" | "Prices to watch — not a buy signal"
    levels_intro: str = ""
    levels_tone: Tone = "neutral"
    levels: list[PlainLevel] = Field(default_factory=list)
    # ---- how much to trust it
    trust_level: str = ""                  # high | medium | low | blocked
    trust_label: str = ""                  # "High" | "Medium" | "Low" | "Do not rely on this"
    trust_headline: str = ""
    trust_points: list[TrustPoint] = Field(default_factory=list)
    trust_checks: list[TrustCheck] = Field(default_factory=list)   # every check that was run, for "show the checks"
    trust_source: str = ""                 # "Checked against the annual report filed with the SEC on ..."
    trust_source_url: Optional[str] = None
    score_range_text: str = ""             # "Likely range 75 to 79"
    score_low: Num = None
    score_high: Num = None
    history_text: str = ""                 # what changed since the last scan of this company
    evidence: list[str] = Field(default_factory=list)   # what has and has not been tested about the method


# ============================================================================== timing: cycle and season
class SeasonalYear(Model):
    year: int                              # the year the window started
    ret: float                             # window return after trading costs


class SeasonalWindow(Model):
    """A stretch of the calendar in which the stock has risen in most years — and passed the tests."""

    start_month: int                       # 1 = January
    months: int                            # length, 1-4
    label: str                             # "Sep to Nov"
    years: int                             # years tested
    hits: int                              # years it rose (after costs)
    hit_rate: float
    base_rate: float                       # share of ALL the stock's windows of this length that rose
    avg_return: float                      # after costs
    median_return: float
    worst: float
    worst_year: int
    best: float
    early_hit_rate: Num = None             # first half of the years
    recent_hit_rate: Num = None            # second half
    p_value: float                         # chance of a record this good if the window were nothing special
    market_hit_rate: Num = None            # how often the S&P 500 rose in the same window, same years
    beat_market: Optional[int] = None      # years the stock did better than the S&P 500 in the window
    market_years: int = 0
    strength: Literal["strong", "moderate", "weak"] = "moderate"
    strength_label: str = ""
    status: Literal["open", "ending", "next", "later"] = "later"
    status_text: str = ""                  # "Open now — runs to the end of January"
    months_to_start: int = 0               # 0 while open
    ends: Optional[str] = None             # ISO date the current / next occurrence ends
    starts: Optional[str] = None           # ISO date the current / next occurrence starts
    text: str = ""
    history: list[SeasonalYear] = Field(default_factory=list)


class MonthStat(Model):
    month: int
    label: str                             # "Jan"
    avg: Num = None
    hit_rate: Num = None
    years: int = 0


class SeasonalReport(Model):
    available: bool = False
    reason: Optional[str] = None           # why not, when not available
    years: int = 0
    first_year: Optional[int] = None
    last_year: Optional[int] = None
    tested: int = 0                        # windows tried
    windows: list[SeasonalWindow] = Field(default_factory=list)       # passing, best first, no overlaps
    months: list[MonthStat] = Field(default_factory=list)
    headline: str = ""


class CyclePoint(Model):
    date: str                              # YYYY-MM
    level: Num = None                      # how high in its usual swing (0 = usual; +2 = unusually high)
    phase: Optional[str] = None


class CycleReport(Model):
    """Where the stock sits in its own up-and-down price swing, and what usually followed."""

    available: bool = False
    reason: Optional[str] = None
    phase: Optional[str] = None            # trough | early_rise | mid | late | peak | falling | unclear
    phase_label: str = ""
    confidence: Optional[Literal["high", "medium", "low"]] = None
    confidence_label: str = ""
    level: Num = None                      # z-score of price against its 3-year average
    direction: Num = None                  # z-score of the 3-month change in that gap
    vs_average: Num = None                 # price vs its 3-year average, e.g. 0.12 = 12% above
    typical_months: Num = None             # median low-to-low length of past swings
    shortest_months: Optional[int] = None
    longest_months: Optional[int] = None
    cycles_seen: int = 0
    months_in_phase: int = 0
    horizon_months: int = 6
    episodes: int = 0                      # past times it entered this phase (with a known outcome)
    episodes_up: int = 0
    median_forward: Num = None             # median return over the horizon after entering this phase
    avg_gain: Num = None
    avg_loss: Num = None
    reward_risk: Num = None                # (chance up x average gain) / (chance down x average loss)
    base_up_rate: Num = None               # any month: share higher after the horizon
    base_median: Num = None
    edge: Optional[Literal["better", "worse", "same", "unknown"]] = None
    headline: str = ""
    text: str = ""
    edge_text: str = ""
    series: list[CyclePoint] = Field(default_factory=list)            # last ten years


class TimingReport(Model):
    symbol: str
    as_of: str = ""
    price: Num = None
    currency: str = "USD"
    cycle: CycleReport = Field(default_factory=CycleReport)
    seasonal: SeasonalReport = Field(default_factory=SeasonalReport)
    summary: str = ""
    tone: Tone = "neutral"
    method_verdict: Optional[str] = None   # works | weak | fails — from the latest market-wide test
    method_test: str = ""                  # what that test found, in words
    notes: list[str] = Field(default_factory=list)


# ======================================================================================= ownership
class InsiderTrade(Model):
    date: Optional[str] = None
    insider: str = ""
    position: str = ""
    kind: Literal["buy", "sell", "award", "exercise", "gift", "other"] = "other"
    kind_label: str = ""
    shares: Num = None
    value: Num = None
    price: Num = None


class FundHolder(Model):
    name: str
    pct_held: Num = None
    shares: Num = None
    value: Num = None
    change: Num = None                     # change in shares held over the last reported quarter
    date: Optional[str] = None


class OwnershipReport(Model):
    """Who owns the company and whether insiders have been buying with their own money."""

    symbol: str
    currency: str = "USD"
    insiders_pct: Num = None
    institutions_pct: Num = None
    institutions_count: Optional[int] = None
    signal: Literal["cluster_buying", "buying", "selling", "mixed", "quiet", "unknown"] = "unknown"
    signal_label: str = ""
    tone: Tone = "neutral"
    headline: str = ""
    text: str = ""
    buyers: int = 0                        # distinct insiders buying on the open market, last 12 months
    sellers: int = 0
    bought_value: Num = None
    sold_value: Num = None
    last_buy: Optional[str] = None
    trades: list[InsiderTrade] = Field(default_factory=list)          # last 12 months, newest first
    holders: list[FundHolder] = Field(default_factory=list)
    holders_text: str = ""
    holders_added: int = 0
    holders_trimmed: int = 0
    notes: list[str] = Field(default_factory=list)
    insiders_url: Optional[str] = None
    holders_url: Optional[str] = None
    filings_url: Optional[str] = None


class ChoiceRow(Model):
    """One question of a comparison you set up: who is ahead on it, by how much, and the numbers."""

    question: str                          # "Which is the better business?"
    winner: Optional[str] = None           # symbol; None when it is too close to call or cannot be compared
    margin: Literal["clear", "slight", "tie", "none"] = "none"
    text: str = ""                         # one plain sentence with the numbers
    values: dict[str, str] = Field(default_factory=dict)   # symbol -> what each one shows ("81/100 (A-)")


class Choice(Model):
    """The scanner's answer to "which one should I choose?" for the companies you chose to compare.

    Built from the same numbers and the same ranking as the verdict, so the two never disagree. ``pick`` is
    None when no company passes the quality bar; ``lean`` then says which is the stronger of them anyway."""

    pick: Optional[str] = None
    pick_name: str = ""
    lean: Optional[str] = None             # the stronger one when none passes the bar
    confidence: Literal["clear", "close", "neither"] = "neither"
    headline: str = ""                     # "Choose NVDA over TSM"
    summary: str = ""                      # why, in two or three sentences
    rows: list[ChoiceRow] = Field(default_factory=list)
    buy_note: str = ""                     # what to do now: the pick's entry price and what the chart says
    against: list[str] = Field(default_factory=list)       # what speaks against the pick
    caveats: list[str] = Field(default_factory=list)


class ScanResult(Model):
    resolution: Resolution
    as_of: datetime
    settings: ScanSettings
    target: StockAnalysis
    peers: list[StockAnalysis] = Field(default_factory=list)
    peer_selection: list[PeerSelection] = Field(default_factory=list)
    peer_note: Optional[str] = None        # e.g. "Only 2 genuine competitors found"
    comparison: Comparison = Field(default_factory=Comparison)
    verdict: FinalVerdict = Field(default_factory=FinalVerdict)
    market: MarketSummary = Field(default_factory=MarketSummary)
    warnings: list[str] = Field(default_factory=list)
    timings: dict[str, float] = Field(default_factory=dict)    # seconds per stage
    plain: Optional[PlainReport] = None    # the beginner's version of this scan
    choice: Optional[Choice] = None        # set when you chose the companies to compare (``compare_with``)
    timing: Optional[TimingReport] = None  # price cycle and seasonal windows of the searched company
    ownership: Optional[OwnershipReport] = None   # insiders and funds of the searched company
    disclaimer: str = ("Decision support, not investment advice. Data from Yahoo Finance may be delayed, "
                       "incomplete or wrong. Verify before trading.")

    @property
    def stocks(self) -> list[StockAnalysis]:
        return [self.target, *self.peers]


class ScanError(Model):
    """Body of a failed scan (HTTP 4xx/5xx)."""

    code: str                              # not_found | not_equity | unsupported_market | data_unavailable | internal
    message: str
    query: str
    suggestions: list[SymbolSuggestion] = Field(default_factory=list)


# ======================================================================================== market mood
class MoodComponent(Model):
    """One reading behind the market-mood meter, scored 0-100 against its own last two years."""

    id: str                                # momentum | strength | breadth | volatility | term | safe_haven | junk
    name: str                              # "Market momentum"
    score: Num = None                      # 0 = extreme fear ... 100 = extreme greed
    label: str = ""                        # "Fear"
    reading: str = ""                      # today's value in words
    explanation: str = ""                  # what it measures, for a beginner


class MoodPoint(Model):
    date: date
    score: Num = None


class MoodCompare(Model):
    label: str                             # "1 week ago"
    score: Num = None
    mood: str = ""


class MarketMood(Model):
    """How fearful or greedy the US stock market is: 0 (extreme fear) to 100 (extreme greed)."""

    as_of: Optional[date] = None
    score: Num = None
    label: str = "Unknown"                 # Extreme fear | Fear | Neutral | Greed | Extreme greed
    tone: Tone = "neutral"
    headline: str = ""
    meaning: str = ""                      # what a long-term investor can take from it
    vix: Num = None
    vix_label: str = ""                    # calm | normal | nervous | panic
    vix_text: str = ""
    components: list[MoodComponent] = Field(default_factory=list)
    compare: list[MoodCompare] = Field(default_factory=list)
    history: list[MoodPoint] = Field(default_factory=list)        # weekly, the last year, oldest first
    notes: list[str] = Field(default_factory=list)


# ================================================================================================ ETFs
class EtfHolding(Model):
    symbol: Optional[str] = None
    name: str
    weight: Num = None                     # fraction of the fund (look-through: of the fund you buy)
    url: Optional[str] = None              # Yahoo Finance page
    is_fund: bool = False                  # itself an ETF / fund (click to check it)


class EtfWeight(Model):
    id: str
    name: str
    weight: Num = None                     # fraction


class EtfCheck(Model):
    id: str
    question: str                          # "What does it cost to own?"
    status: Literal["pass", "warn", "fail", "info"]
    answer: str                            # "Very little — 0.09% a year"
    detail: str = ""


class EtfReturn(Model):
    label: str                             # "1 year" | "3 years, per year" ...
    value: Num = None                      # fraction, dividends included


class EtfReport(Model):
    """What an exchange-traded fund holds and the checks an investor runs before buying one."""

    kind: Literal["etf"] = "etf"
    query: str
    symbol: str
    name: str
    exchange: Optional[str] = None
    currency: str = "USD"
    family: Optional[str] = None
    category: Optional[str] = None
    fund_type: str = ""                    # broad_index | bond | sector | portfolio | leveraged | option_income ...
    fund_type_label: str = ""
    description: Optional[str] = None
    yahoo_url: str = ""
    holdings_url: str = ""
    price: Num = None
    change_pct: Num = None
    price_as_of: Optional[date] = None
    inception: Optional[date] = None
    assets: Num = None                     # total net assets, fund currency
    expense_ratio: Num = None              # fraction a year
    distribution_yield: Num = None         # fraction
    turnover: Num = None                   # fraction a year
    holdings_pe: Num = None                # price / earnings of the stocks it holds
    avg_daily_value: Num = None            # average value traded per day, fund currency
    fifty_two_week_low: Num = None
    fifty_two_week_high: Num = None
    asset_classes: list[EtfWeight] = Field(default_factory=list)
    sectors: list[EtfWeight] = Field(default_factory=list)
    bond_ratings: list[EtfWeight] = Field(default_factory=list)
    holdings: list[EtfHolding] = Field(default_factory=list)
    holdings_note: Optional[str] = None
    look_through: list[EtfHolding] = Field(default_factory=list)
    look_through_of: Optional[str] = None  # the fund whose holdings ``look_through`` lists
    top10_weight: Num = None
    returns: list[EtfReturn] = Field(default_factory=list)
    volatility: Num = None                 # annualised, last three years
    worst_drop: Num = None                 # deepest fall from a high, last five years (negative fraction)
    worst_drop_text: str = ""
    trend_text: str = ""
    checks: list[EtfCheck] = Field(default_factory=list)
    answer: str = ""
    answer_tone: Tone = "neutral"
    answer_reason: str = ""
    timing: str = ""                       # what the market mood and the trend say about buying now
    leverage: Num = None                   # daily multiple of a leveraged / inverse fund: 3.0, -2.0 ...
    warning: Optional[str] = None          # shown above everything else (leveraged funds)
    chart: Optional[ChartData] = None
    glossary: list[PlainTerm] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    disclaimer: str = ("A research aid, not financial advice. Fund data comes from Yahoo Finance and can be late or "
                       "incomplete: check the fund provider's own page before investing.")


# ======================================================================================== market scans
class ScanPick(Model):
    """One stock on a market-wide timing scan."""

    symbol: str
    name: str = ""
    sector: str = ""
    market: str = "US"
    currency: str = "USD"
    price: Num = None
    market_cap: Num = None
    phase: Optional[str] = None
    phase_label: str = ""
    confidence: Optional[str] = None
    episodes: int = 0
    episodes_up: int = 0
    median_forward: Num = None
    reward_risk: Num = None
    vs_average: Num = None
    typical_months: Num = None
    window: Optional[SeasonalWindow] = None
    text: str = ""


class PhaseEvidence(Model):
    """What followed, across every stock in the scan, when a stock entered this phase."""

    phase: str
    label: str
    events: int = 0
    stocks: int = 0
    up_rate: Num = None                    # share higher after the horizon
    median_return: Num = None
    beat_rate: Num = None                  # share that beat the typical stock over the same months
    median_excess: Num = None              # median return minus the average stock's


class SeasonalYearEvidence(Model):
    year: int
    picked: int = 0
    picked_hit_rate: Num = None
    picked_avg: Num = None
    all_hit_rate: Num = None
    all_avg: Num = None


class SeasonalEvidence(Model):
    """Walk-forward test: windows chosen with only the years before, then checked on the year after."""

    years: str = ""
    picked: int = 0
    picked_hit_rate: Num = None
    picked_avg: Num = None
    baseline: int = 0
    baseline_hit_rate: Num = None
    baseline_avg: Num = None
    beat_rate: Num = None                  # share of chosen windows that beat the typical stock in the same months
    verdict: Literal["works", "weak", "fails", "unknown"] = "unknown"
    text: str = ""
    by_year: list[SeasonalYearEvidence] = Field(default_factory=list)


class TimingScan(Model):
    as_of: str
    month_label: str = ""
    universe: int = 0
    analysed: int = 0
    universe_text: str = ""
    cycle_picks: list[ScanPick] = Field(default_factory=list)
    cycle_headline: str = ""
    cycle_text: str = ""
    cycle_evidence: list[PhaseEvidence] = Field(default_factory=list)
    cycle_evidence_text: str = ""
    cycle_verdict: Literal["works", "weak", "fails", "unknown"] = "unknown"
    phase_counts: dict[str, int] = Field(default_factory=dict)
    seasonal_open: list[ScanPick] = Field(default_factory=list)
    seasonal_next: list[ScanPick] = Field(default_factory=list)
    seasonal_headline: str = ""
    seasonal_text: str = ""
    seasonal_evidence: SeasonalEvidence = Field(default_factory=SeasonalEvidence)
    next_month_label: str = ""
    notes: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class ScanJob(Model):
    state: Literal["idle", "running", "ready", "failed"] = "idle"
    pct: float = 0.0
    label: str = ""
    started_at: Optional[str] = None
    error: Optional[str] = None
    result: Optional[TimingScan] = None


# ============================================================================================ screener
class ScreenFilter(Model):
    id: str
    label: str
    field: str                             # Yahoo screener field
    op: Literal["gte", "lte"]
    unit: str = ""                         # "%", "x", "B", "years"
    hint: str = ""


class ScreenPreset(Model):
    id: str
    name: str
    text: str
    values: dict[str, float] = Field(default_factory=dict)
    sort: str = "score"


class CompanyScore(Model):
    """The fundamentals score worked out for the screener (no competitor comparison, not recorded)."""

    symbol: str
    score: Num = None
    grade: str = ""
    passed: bool = False                   # above the 70-point bar
    confidence: Num = None
    template: str = ""                     # which scoring template fits the business
    strength: str = ""
    weakness: str = ""
    error: Optional[str] = None
    as_of: str = ""


class ScreenRow(Model):
    symbol: str
    name: str = ""
    exchange: Optional[str] = None
    currency: Optional[str] = None
    price: Num = None
    market_cap: Num = None
    trailing_pe: Num = None
    forward_pe: Num = None
    price_to_book: Num = None
    dividend_yield: Num = None
    change_52w: Num = None
    analyst_rating: Num = None
    fscore: Optional[CompanyScore] = None


class ScreenResult(Model):
    total: Optional[int] = None
    offset: int = 0
    rows: list[ScreenRow] = Field(default_factory=list)
    description: str = ""
    sort: str = ""
    ranked: bool = False                   # all rows are here, to be ranked by the fundamentals score
    note: str = ""
    error: Optional[str] = None


class ScreenerSpec(Model):
    filters: list[ScreenFilter] = Field(default_factory=list)
    presets: list[ScreenPreset] = Field(default_factory=list)
    sectors: list[str] = Field(default_factory=list)
    sorts: dict[str, str] = Field(default_factory=dict)


# =========================================================================================== watchlist
class WatchRow(Model):
    symbol: str
    name: str = ""
    kind: str = "stock"                    # stock | etf | unknown
    currency: str = "USD"
    price: Num = None
    change_pct: Num = None
    phase: Optional[str] = None
    phase_label: str = ""
    confidence: Optional[str] = None
    window: Optional[SeasonalWindow] = None
    insider_signal: Optional[str] = None
    insider_label: str = ""
    kind_label: str = ""                   # "3x leveraged ETF" ...
    alerts: list[str] = Field(default_factory=list)
    error: Optional[str] = None


class WatchList(Model):
    name: str
    symbols: list[str] = Field(default_factory=list)


class WatchView(Model):
    name: str
    rows: list[WatchRow] = Field(default_factory=list)
    alerts: list[str] = Field(default_factory=list)


# ======================================================================================= timing calls
class TimingCall(Model):
    """A timing call written down on the day it was published, graded once its window has closed."""

    date: str
    symbol: str
    name: str = ""
    kind: Literal["seasonal", "cycle"]
    claim: str = ""
    currency: str = "USD"
    price: Num = None                      # price when the call was written down
    ends: str = ""                         # date the call is graded on
    expected_hit_rate: Num = None          # how often the pattern worked before
    price_now: Num = None
    stock_return: Num = None
    market_return: Num = None
    graded: bool = False
    hit: Optional[bool] = None


class TimingRecord(Model):
    calls: int = 0
    graded: int = 0
    hits: int = 0
    hit_rate: Num = None
    expected_hit_rate: Num = None
    avg_return: Num = None
    avg_market: Num = None
    headline: str = ""
    recent: list[TimingCall] = Field(default_factory=list)


# ========================================================================================== portfolio
class Trade(Model):
    """One buy or sale, in the currency the security trades in."""

    id: str
    symbol: str
    side: Literal["buy", "sell"] = "buy"
    shares: float
    price: float                           # per share
    date: date
    note: str = ""                         # why — written by the investor


class PortfolioFile(Model):
    base: Literal["CAD", "USD"] = "CAD"    # the currency totals are shown in
    trades: list[Trade] = Field(default_factory=list)


class Position(Model):
    symbol: str
    name: str = ""
    kind: str = "stock"                    # stock | etf | leveraged | unknown
    kind_label: str = ""
    leverage: Num = None
    currency: str = "USD"
    sector: str = ""
    shares: float = 0.0
    avg_cost: Num = None                   # per share, own currency
    price: Num = None
    value: Num = None                      # own currency
    value_base: Num = None
    cost_base: Num = None
    weight: Num = None                     # share of the portfolio's value
    change_pct: Num = None                 # today
    day_change_base: Num = None
    gain: Num = None                       # unrealised, own currency
    gain_pct: Num = None
    gain_base: Num = None                  # unrealised, base currency (includes the exchange-rate move)
    realized_base: Num = None
    first_bought: Optional[date] = None
    days_held: Optional[int] = None
    earnings_date: Optional[date] = None
    swing: Optional["SwingStatus"] = None  # leveraged holdings only: where it stands against the quick-swing plan
    notes: list[str] = Field(default_factory=list)
    error: Optional[str] = None


class Exposure(Model):
    """A sector or a company, with how much of your money is in it directly and through funds."""

    id: str
    name: str
    weight: float = 0.0                    # share of the portfolio
    direct: float = 0.0
    via_funds: float = 0.0
    benchmark: Num = None                  # the same sector's share of the S&P 500
    sources: list[str] = Field(default_factory=list)   # symbols it comes from


class Scenario(Model):
    id: str
    name: str
    period: str = ""
    portfolio: Num = None                  # return over the period, today's holdings
    loss_base: Num = None                  # money that would be lost on today's value
    sp500: Num = None
    tsx: Num = None
    stand_ins: list[str] = Field(default_factory=list)   # holdings too young: the S&P 500 stood in for them
    text: str = ""


class PortfolioAlert(Model):
    level: Literal["fail", "warn", "info"] = "info"
    symbol: Optional[str] = None
    title: str
    detail: str = ""


class IndexComparison(Model):
    symbol: str
    name: str = ""
    yours: Num = None                      # today's value of your holdings, base currency
    index_value: Num = None                # the same money, in and out on the same days, in the index fund
    difference: Num = None
    skipped: list[str] = Field(default_factory=list)
    text: str = ""


class CurrencyShare(Model):
    currency: str
    weight: float


class PortfolioView(Model):
    as_of: str = ""
    base: str = "CAD"
    usd_cad: Num = None
    positions: list[Position] = Field(default_factory=list)
    closed: list[Position] = Field(default_factory=list)       # fully sold, with what was made or lost
    value: Num = None
    cost: Num = None
    gain: Num = None
    gain_pct: Num = None
    day_change: Num = None
    day_change_pct: Num = None
    realized: Num = None
    alerts: list[PortfolioAlert] = Field(default_factory=list)
    sectors: list[Exposure] = Field(default_factory=list)
    companies: list[Exposure] = Field(default_factory=list)
    look_through_share: Num = None         # share of the money whose companies are known
    currencies: list[CurrencyShare] = Field(default_factory=list)
    scenarios: list[Scenario] = Field(default_factory=list)
    index: Optional[IndexComparison] = None
    trades: list[Trade] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class Quote(Model):
    symbol: str
    name: str = ""
    currency: str = "USD"
    price: Num = None
    kind: str = "stock"
    kind_label: str = ""



# =========================================================================================== swings
class SwingPlan(Model):
    """How a swing position is closed. Fractions of the buy price; None = no such order."""

    target: Num = None
    stop: Num = None
    days: int = 10
    bounce: bool = False                   # sell at the next open after the first close above the 5-day average
    label: str = ""


class SwingStats(Model):
    """How a plan did on past setups (a 2x position, after costs)."""

    trades: int = 0
    win_rate: Num = None
    avg: Num = None
    avg_win: Num = None
    avg_loss: Num = None
    worst: Num = None
    best: Num = None
    avg_days: Num = None
    stopped: Num = None                    # share of trades closed by the stop
    hit_target: Num = None
    early_avg: Num = None                  # before 2017
    early_trades: int = 0
    late_avg: Num = None                   # since 2017
    late_trades: int = 0
    first: Optional[str] = None
    any_day_avg: Num = None                # the same plan entered on any momentum day
    any_day_win_rate: Num = None


class SwingAccount(Model):
    """A small account taking the trades a person could take (five positions of 10%), against the index."""

    low: Num = None                        # growth a year: the lower and higher of two ways of choosing
    high: Num = None                       # when more setups appear than there are free slots
    deepest_fall: Num = None
    since_low: Num = None                  # the same since 2017
    since_high: Num = None
    trades_per_year: Num = None
    index_per_year: Num = None             # the S&P 500 fund, bought and held over the same years
    index_deepest_fall: Num = None
    index_since: Num = None
    from_date: Optional[str] = None
    text: str = ""


class SwingPlanResult(Model):
    id: str
    title: str
    entry: str = "dip"                     # dip | breakout
    plan: SwingPlan
    stats: SwingStats
    account: Optional[SwingAccount] = None
    verdict: str = ""                      # works | weak | fails
    text: str = ""


class SwingFund(Model):
    symbol: str
    name: str = ""
    price: Num = None
    day_range: Num = None                  # typical distance between a day's high and low
    dollar_volume: Num = None              # traded a day, recently
    thin: bool = False                     # so little traded that buying and selling costs more than tested


class SwingRow(Model):
    """A US momentum stock, with its 2x fund when one exists."""

    symbol: str
    name: str = ""
    sector: str = ""
    price: Num = None
    gain_6m: Num = None
    rank: Num = None                       # 0..1 among the scanned companies
    fund: Optional[SwingFund] = None
    other_funds: list[str] = Field(default_factory=list)
    dip: bool = False
    status: str = ""                       # buy | strong | uptrend | weak (set for stocks that have a 2x fund)
    tested: bool = True                    # False: outside the list the plan was tested on
    sell_by: Optional[date] = None         # the tenth trading day after the buy
    fall_3d: Num = None
    bounce_level: Num = None               # today's 5-day average: a close above it is "the bounce"
    day_range: Num = None                  # a 2x position's typical daily high-to-low range
    record: Optional[SwingStats] = None    # this stock's own past dips under the tested plan
    earnings_date: Optional[date] = None
    earnings_soon: bool = False
    text: str = ""


class SwingScan(Model):
    as_of: str = ""
    session: str = ""                      # the trading day the signals were decided on
    universe: int = 0
    universe_text: str = ""
    history_from: str = ""
    momentum_count: int = 0
    with_fund: int = 0
    headline: str = ""
    text: str = ""
    tested_plan: Optional[SwingPlan] = None
    setups: list[SwingRow] = Field(default_factory=list)
    board: list[SwingRow] = Field(default_factory=list)     # every stock with a 2x fund that trades enough
    buy_on: Optional[date] = None          # the next trading day: a setup is bought at its open
    watching: int = 0                      # strong stocks on the board, waiting for a dip
    funds_listed: int = 0                  # 2x funds that follow one stock, before the "trades enough" cut
    rows: list[SwingRow] = Field(default_factory=list)
    evidence: list[SwingPlanResult] = Field(default_factory=list)
    bottom_line: str = ""
    notes: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class SwingPlanTest(Model):
    """One exit plan tried on every past dip (and, when asked, on one stock)."""

    plan: SwingPlan
    market: SwingStats
    breakout: Optional[SwingStats] = None
    account: Optional[SwingAccount] = None
    tested_plan: Optional[SwingPlan] = None
    tested: Optional[SwingStats] = None
    symbol: Optional[str] = None
    symbol_stats: Optional[SwingStats] = None
    symbol_tested: Optional[SwingStats] = None
    verdict: str = ""
    text: str = ""
    notes: list[str] = Field(default_factory=list)


class SwingCall(Model):
    """A paper trade: a dip setup written down on the day, bought at the next open, closed by the tested plan."""

    date: str
    symbol: str
    name: str = ""
    fund: str = ""
    status: str = "waiting"                # waiting | open | closed
    entry_date: Optional[str] = None
    entry_price: Num = None
    exit_date: Optional[str] = None
    exit_price: Num = None
    reason: str = ""
    days: Optional[int] = None
    ret: Num = None                        # so far, or final
    win: Optional[bool] = None
    index_ret: Num = None                  # the S&P 500 fund over the same days
    yours_status: str = ""
    yours_ret: Num = None
    yours_reason: str = ""


class SwingRecord(Model):
    headline: str = ""
    calls: int = 0
    closed: int = 0
    wins: int = 0
    win_rate: Num = None
    avg: Num = None
    index_avg: Num = None
    plan_label: str = ""
    yours_label: str = ""
    yours_closed: int = 0
    yours_wins: int = 0
    yours_avg: Num = None
    recent: list[SwingCall] = Field(default_factory=list)


class SwingStatus(Model):
    """A leveraged holding measured against the tested quick-swing plan."""

    trading_days: int = 0
    limit: int = 10
    bounced_on: Optional[date] = None
    stop_hit: bool = False
    too_big: bool = False
    action: str = "hold"                   # hold | sell
    text: str = ""


Position.model_rebuild()
