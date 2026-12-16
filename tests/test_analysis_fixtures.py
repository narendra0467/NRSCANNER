"""The real analysis stack run offline over recorded Yahoo data.

These pin invariants (scores in range, plans internally consistent, nothing non-finite in the output)
and a few calibration anchors that should survive any reasonable re-tuning: an excellent business clears
the gate, a cash-burning one does not, and each kind of company is scored on the right template.
"""

from __future__ import annotations

import json

import pytest

from nrscanner import engine
from nrscanner.core import validate_curve
from nrscanner.fundamentals import build_facts, score_fundamentals
from nrscanner.fundamentals.templates import PILLAR_ORDER, PILLAR_WEIGHTS, PLANS, C
from nrscanner.models import PeerSelection, Resolution, ScanSettings
from nrscanner.peers.discover import affiliated, identity, size_score, strip_suffix
from nrscanner.peers.resolve import classify, parse_query
from nrscanner.peers.textsim import similarity
from nrscanner.technicals import analyze, build_chart
from nrscanner.technicals.adapter import T as TECH_CURVES
from nrscanner.valuation import evaluate
from nrscanner.valuation import engine as valuation_engine
from nrscanner.valuation.models import enterprise_dcf, growth_path, terminal_growth, terminal_ronic
from nrscanner.valuation.multiples import ABS, ABS_PLAN, ABS_PLAN_UNPROFITABLE
from nrscanner.verdict import assess_risk, summarize_market
from nrscanner.verdict.risk import RISK_CURVES
from tests.conftest import EQUITY_SYMBOLS, load_fixture


def industry_for(company, industries):
    key = company.profile.industry_key
    region = "ca" if company.profile.market == "CA" else "us"
    snapshot = industries.get((key, region))
    if snapshot is None or len(snapshot.quotes) < 8:
        snapshot = industries.get((key, "us")) or snapshot
    return snapshot


@pytest.fixture(scope="module")
def analysed(all_companies, market, industries):
    """symbol -> (company, facts, valuation, fundamental, risk, technical, chart) for every fixture."""
    out = {}
    summary = summarize_market(market)
    for symbol, company in all_companies.items():
        facts = build_facts(company, market)
        valuation = evaluate(company, facts, market, industry=industry_for(company, industries))
        fundamental = score_fundamentals(company, facts, valuation)
        risk = assess_risk(company, facts, market)
        technical = analyze(company, market, settings=ScanSettings(), fundamental=fundamental, valuation=valuation,
                            risk=risk, market_summary=summary)
        out[symbol] = (company, facts, valuation, fundamental, risk, technical, build_chart(company, market, technical))
    return out


# ------------------------------------------------------------------------------------------- tables
def test_every_curve_is_valid():
    for table in (C, ABS, TECH_CURVES, RISK_CURVES):
        for name, curve in table.items():
            validate_curve(curve)
    for curve in (valuation_engine.PERCENTILE_CURVE, valuation_engine.HISTORY_RATIO_CURVE, valuation_engine.UPSIDE_CURVE):
        validate_curve(curve)


def test_template_tables_are_consistent():
    assert set(PILLAR_WEIGHTS) == set(PLANS) == set(ABS_PLAN) == set(valuation_engine.BLEND)
    for template, weights in PILLAR_WEIGHTS.items():
        assert set(weights) == set(PILLAR_ORDER) and sum(weights.values()) == pytest.approx(100.0), template
        for pillar, plan in PLANS[template].items():
            assert plan and all(curve in C and weight > 0 for _, weight, curve in plan), (template, pillar)
    for plan in list(ABS_PLAN.values()) + [ABS_PLAN_UNPROFITABLE]:
        assert all(curve in ABS for _, _, curve in plan)
    assert sum(valuation_engine.LENS_WEIGHTS.values()) == pytest.approx(1.0)


@pytest.mark.parametrize("symbol,template", [("MSFT", "general"), ("JPM", "bank"), ("RY.TO", "bank"), ("MFC.TO", "insurer"),
                                             ("O", "reit"), ("ENB.TO", "utility"), ("CNQ.TO", "cyclical")])
def test_templates_and_plan_facts_exist(analysed, symbol, template):
    _, facts, _, fundamental, *_ = analysed[symbol]
    assert facts.template == fundamental.template == template
    missing = [fid for plan in PLANS[template].values() for fid, _, _ in plan if fid not in facts]
    assert not missing, f"plan references facts that build_facts never produces: {missing}"


# --------------------------------------------------------------------------------------- invariants
@pytest.mark.parametrize("symbol", EQUITY_SYMBOLS)
def test_report_invariants(analysed, symbol):
    company, facts, valuation, fundamental, risk, technical, chart = analysed[symbol]
    assert 0.0 <= fundamental.score <= 100.0 and 0.0 <= fundamental.confidence <= 100.0
    assert fundamental.passed_gate == (fundamental.score > 70.0)
    assert [p.id for p in fundamental.pillars] == list(PILLAR_ORDER)
    assert sum(p.weight for p in fundamental.pillars) == pytest.approx(100.0)
    used = [p for p in fundamental.pillars if p.sufficient]
    assert used and sum(p.effective_weight for p in used) == pytest.approx(100.0, abs=0.1)
    for pillar in fundamental.pillars:
        assert 0.0 <= pillar.coverage <= 1.0
        assert pillar.score is None or 0.0 <= pillar.score <= 100.0
        for metric in pillar.metrics:
            assert metric.score is None or 0.0 <= metric.score <= 100.0
            assert metric.value is not None or metric.reason or metric.display != "—" or metric.interpretation
    caps = [f.cap for f in fundamental.flags if f.cap is not None]
    if caps:
        assert fundamental.score <= min(caps) + 1e-9
    assert fundamental.summary and fundamental.grade
    assert valuation.score is None or 0.0 <= valuation.score <= 100.0
    if valuation.fair_value:
        fair = valuation.fair_value
        assert 0 < fair.bear <= fair.base <= fair.bull
        assert sum(m.weight for m in valuation.models) == pytest.approx(1.0, abs=0.01)
    assert risk.risk_score is None or 0.0 <= risk.risk_score <= 100.0
    assert len(chart.candles) > 200 and {"SMA 50", "SMA 200"} <= set(chart.overlays)
    for report in (fundamental, valuation, risk, technical, chart):
        payload = report.model_dump_json()
        assert "NaN" not in payload and "Infinity" not in payload
        json.loads(payload)


@pytest.mark.parametrize("symbol", EQUITY_SYMBOLS)
def test_trade_plan_is_internally_consistent(analysed, symbol):
    company, *_rest, technical, _chart = analysed[symbol]
    plan = technical.plan
    assert plan is not None and plan.action in ("buy_limit_pullback", "buy_stop_breakout", "buy_now", "wait")
    assert technical.score is None or 0.0 <= technical.score <= 100.0
    if not plan.has_entry:
        assert plan.entry is None and plan.stop is None and not plan.targets
        assert plan.triggers or plan.rationale, "a wait plan must say what it is waiting for"
        return
    prices = [plan.stop, plan.entry] + [t.price for t in plan.targets]
    assert prices == sorted(prices) and len(set(prices)) == len(prices), f"stop < entry < TP1 < TP2 < TP3 violated: {prices}"
    assert plan.targets and plan.targets[0].label == "TP1"
    assert plan.entry_zone_low <= plan.entry <= plan.entry_zone_high + 1e-9
    assert 0.0 < plan.stop_pct <= 0.16                                   # hard maximum stop distance
    assert plan.reward_risk and plan.reward_risk >= 1.5
    for target in plan.targets:
        assert target.reward_risk == pytest.approx((target.price - plan.entry) / (plan.entry - plan.stop), rel=0.02)
    for value in prices:
        assert round(value, 2) == pytest.approx(value, abs=1e-9), "prices must sit on a one-cent tick"
    if plan.action == "buy_limit_pullback":
        assert plan.entry <= company.price * 1.001, "a pullback limit is never above the market"
    if plan.position:
        assert plan.position.shares > 0
        assert plan.position.risk_amount <= ScanSettings().account_size * ScanSettings().risk_pct * 1.01
        assert plan.position.position_pct <= 0.2001


# -------------------------------------------------------------------------------------- calibration
def test_calibration_anchors(analysed):
    score = {symbol: values[3].score for symbol, values in analysed.items()}
    for strong in ("TSM", "MSFT", "NVDA"):
        assert score[strong] > 70, f"{strong} should clear the gate ({score[strong]})"
    for weak in ("RIVN", "WEED.TO", "INTC", "GME"):
        assert score[weak] <= 70, f"{weak} should not clear the gate ({score[weak]})"
    assert score["RIVN"] < 40 and score["WEED.TO"] < 40
    assert score["TSM"] > score["INTC"] + 25
    rivn_flags = {f.code for f in analysed["RIVN"][3].flags}
    assert {"losses_and_burn", "distress"} & rivn_flags
    assert analysed["RIVN"][2].score is None, "a loss-maker with only a sales multiple gets no valuation score"


def test_currency_is_handled_for_cad_traded_usd_reporter(analysed):
    company, facts, valuation, *_ = analysed["SHOP.TO"]
    fx = company.fx_fin_to_trade
    assert facts.get("market_cap_fin") == pytest.approx(facts.get("market_cap") / fx)
    ps = next(m for m in valuation.multiples if m.id == "ps")
    assert ps.value == pytest.approx(facts.get("market_cap_fin") / facts.get("revenue_ttm"), rel=1e-6)
    assert facts.fact("eps_ttm_trade").currency == "CAD" and facts.fact("revenue_ttm").currency == "USD"
    adr = analysed["TSM"][1]                       # ADR: EPS per listed share, not per ordinary share
    assert adr.get("eps_ttm_trade") == pytest.approx(adr.get("market_cap") / adr.get("shares_outstanding") / 25, rel=0.6)
    assert 5 < adr.get("price") / adr.get("eps_ttm_trade") < 80


# ------------------------------------------------------------------------------------------- models
def test_dcf_building_blocks():
    path = growth_path(0.30, 0.03)
    assert len(path) == 10 and path[0] == 0.30 and all(a > b for a, b in zip(path, path[1:])) and path[-1] > 0.03
    assert growth_path(-0.05, 0.03)[1] > -0.05                         # declines fade back up towards terminal
    assert terminal_growth(0.0515) == 0.03 and terminal_growth(0.02) == 0.02 and terminal_growth(None) == 0.025
    assert terminal_ronic(0.09, 0.33) == pytest.approx(0.19) and terminal_ronic(0.09, 0.05) == pytest.approx(0.11)
    base, share = enterprise_dcf(100.0, 0.20, 0.20, 0.21, growth_path(0.10, 0.03), 0.09, 0.20, 0.03, 0.15)
    assert base > 0 and 0.3 < share < 0.9
    assert enterprise_dcf(100.0, 0.25, 0.25, 0.21, growth_path(0.10, 0.03), 0.09, 0.20, 0.03, 0.15)[0] > base
    assert enterprise_dcf(100.0, 0.20, 0.20, 0.21, growth_path(0.10, 0.03), 0.11, 0.20, 0.03, 0.15)[0] < base
    assert enterprise_dcf(100.0, 0.20, 0.20, 0.21, growth_path(0.20, 0.03), 0.09, 0.20, 0.03, 0.15)[0] > base


# -------------------------------------------------------------------------------------------- peers
@pytest.mark.parametrize("query,expected", [
    ("amd", ("AMD", None)), ("BRK.B", ("BRK-B", None)), ("brk/b", ("BRK-B", None)), ("BRK B", ("BRK-B", None)),
    ("RCI.B.TO", ("RCI-B", ".TO")), ("TSX:SHOP", ("SHOP", ".TO")), ("SHOP:CA", ("SHOP", ".TO")),
    ("AMD US", ("AMD", "")), ("NYSE:RY", ("RY", "")), ("shop.to", ("SHOP", ".TO")), ("TSXV:LMN", ("LMN", ".V")),
    ("REI.UN", ("REI-UN", None)), ("royal bank", (None, None)), ("X:Y", (None, None)),
])
def test_parse_query(query, expected):
    assert parse_query(query) == expected


def test_classify_and_identity_helpers():
    equity = {"quoteType": "EQUITY", "exchange": "NMS", "shortName": "Advanced Micro Devices, Inc."}
    assert classify("AMD", equity) == "major"
    assert classify("XYZ", {**equity, "exchange": "PNK"}) == "otc"
    assert classify("SPY", {"quoteType": "ETF", "exchange": "PCX"}) == "not_equity"
    assert classify("NVDA.TO", {"quoteType": "EQUITY", "exchange": "TOR", "shortName": "NVIDIA CDR (CAD HEDGED)"}) == "cdr"
    assert classify("BMO-PE.TO", {"quoteType": "EQUITY", "exchange": "TOR", "shortName": "BMO PREF SHARES"}) == "preferred"
    assert classify("NESN.SW", {**equity, "exchange": "EBS"}) == "foreign" and classify("ZZ", None) == "missing"
    assert identity("Royal Bank of Canada") == identity("ROYAL BANK OF CANADA") != identity("Bank of Montreal")
    assert affiliated("Brookfield Corporation", "Brookfield Asset Management Ltd.")
    assert not affiliated("Royal Bank of Canada", "Royal Gold, Inc.")       # "royal" is too generic to imply ownership
    assert strip_suffix("SHOP.TO") == "SHOP" and strip_suffix("AMD") == "AMD"
    assert size_score(100, 100) == 1.0 and size_score(1, 100) == 0.0 and 0 < size_score(30, 100) < 1


def test_business_description_similarity_ranks_the_real_competitor():
    docs = {
        "T": ("Designs graphics processors and data center accelerators for artificial intelligence and gaming.", "Target"),
        "close": ("Designs microprocessors, graphics processors and accelerators for data center, gaming and artificial intelligence.", "Close Co"),
        "far": ("Operates regulated electric and natural gas utilities serving residential customers.", "Far Co"),
    }
    result = similarity("T", docs)
    assert result["close"][0] > result["far"][0] and result["close"][0] > 0.3
    assert similarity("T", {"T": ("", "x"), "b": ("anything here", "y")})["b"][0] is None


# ------------------------------------------------------------------------------- whole engine, offline
def test_full_scan_offline(monkeypatch, industries):
    class Provider:
        def screen_industry(self, key, region="us", size=60):
            return industries.get((key, region)) or industries.get((key, "us"))

    monkeypatch.setenv("NRSCANNER_STRICT", "1")
    monkeypatch.setattr(engine.peers, "resolve_query", lambda q, p: Resolution(query=q, symbol=q.upper()))
    monkeypatch.setattr(engine.peers, "discover_peers", lambda c, p, n=3: (
        [PeerSelection(symbol=s, name=s, reason=f"{s} competes with {c.symbol}") for s in ("NVDA", "AVGO", "INTC")], None))
    monkeypatch.setattr(engine, "load_company", lambda s, p, **k: load_fixture(s))
    monkeypatch.setattr(engine, "load_market", lambda p, companies=(): load_fixture("_market"))

    result = engine.run_scan("AMD", settings=ScanSettings(), provider=Provider())
    assert [s.company.symbol for s in result.stocks] == ["AMD", "NVDA", "AVGO", "INTC"]
    assert result.target.company.is_target and all(s.company.peer_reason for s in result.peers)
    for stock in result.stocks:
        below = not stock.fundamental.passed_gate                # chart prices for every stock, whatever its score
        assert stock.technical is not None and stock.technical_status == ("forced" if below else "analysed")
        assert stock.entry is not None and (stock.entry.state == "below_bar") == below
        assert stock.chart is not None and stock.verdict.rank in (1, 2, 3, 4) and stock.verdict.rating_label
    ranks = sorted(s.verdict.rank for s in result.stocks)
    assert ranks == [1, 2, 3, 4]
    verdict = result.verdict
    assert len(verdict.ranking) == 4 and verdict.headline and verdict.narrative
    if verdict.winner:
        winner = next(s for s in result.stocks if s.company.symbol == verdict.winner)
        assert winner.fundamental.passed_gate and winner.verdict.rank == 1
    else:
        assert verdict.none_qualify and not any(s.fundamental.passed_gate for s in result.stocks)
    assert len(result.comparison.rows) > 25 and result.comparison.symbols[0] == "AMD"
    for row in result.comparison.rows:
        assert set(row.best) <= set(result.comparison.symbols) and set(row.worst) <= set(result.comparison.symbols)
        if row.best and row.higher_is_better is not None:
            known = {s: v for s, v in row.values.items() if v is not None}
            top = max(known.values()) if row.higher_is_better else min(known.values())
            assert all(known[s] == pytest.approx(top) for s in row.best)
    payload = result.model_dump_json()
    assert "NaN" not in payload and json.loads(payload)["resolution"]["symbol"] == "AMD"

    forced = engine.run_scan("AMD", settings=ScanSettings(force_technicals=True), provider=Provider())
    assert all(s.technical is not None for s in forced.stocks)
    assert {s.technical_status for s in forced.stocks} <= {"analysed", "forced"}
