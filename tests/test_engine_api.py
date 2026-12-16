"""Orchestration and HTTP layer, with the analysis modules replaced by tiny fakes.

These tests pin the rules that belong to the engine itself: the strict "> 70" technical gate, the
force override, how peers are dropped, what is refused, progress reporting, and the API's error mapping
and Server-Sent-Events framing. The real analysis modules have their own tests.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from nrscanner import api, engine
from nrscanner.data import SymbolNotFound
from nrscanner.errors import ScanFailure
from nrscanner.facts import Facts
from nrscanner.models import (
    ChartData,
    CompanyCard,
    Comparison,
    EtfReport,
    FinalVerdict,
    FundamentalReport,
    MarketSummary,
    PeerSelection,
    RankEntry,
    Resolution,
    RiskReport,
    ScanSettings,
    StockVerdict,
    SymbolSuggestion,
    TechnicalReport,
    ValuationReport,
)
from tests.conftest import load_fixture


class FakeProvider:
    """Stands in for YahooProvider: the engine only calls screen_industry on it directly."""

    def screen_industry(self, key, region="us", size=60):
        return load_fixture("_industries").get((key, region)) or load_fixture("_industries")[("semiconductors", "us")]


@pytest.fixture
def wired(monkeypatch):
    """Engine wired to fixtures + fakes. Returns a dict the test can tweak (scores, peers, calls)."""
    state = {
        "scores": {"AMD": 82.0, "NVDA": 91.0, "AVGO": 70.0, "INTC": 41.0},
        "peers": ["NVDA", "AVGO", "INTC"],
        "analyzed": [],
        "analyze_error": None,
        "missing": set(),
    }
    monkeypatch.delenv("NRSCANNER_STRICT", raising=False)

    def resolve_query(query, provider):
        symbol = query.strip().upper()
        return Resolution(query=query, symbol=symbol, alternatives=[SymbolSuggestion(symbol=symbol + ".TO")])

    def discover_peers(company, provider, n=3):
        picks = [PeerSelection(symbol=s, name=s, reason=f"{s} competes with {company.symbol}") for s in state["peers"]]
        return picks, None

    def fake_load_company(symbol, provider, **kwargs):
        if symbol in state["missing"]:
            raise SymbolNotFound(symbol)
        return load_fixture(symbol)

    def build_facts(company, market):
        return Facts(symbol=company.symbol, currency=company.profile.currency,
                     financial_currency=company.profile.financial_currency)

    def score_fundamentals(company, facts, valuation, *, gate_threshold=70.0):
        score = state["scores"][company.symbol]
        # deliberately wrong passed_gate: the engine must own the gate decision
        return FundamentalReport(template="general", template_label="General", score=score, grade="B",
                                 gate_threshold=0.0, passed_gate=not (score > gate_threshold), confidence=88.0)

    def analyze(company, market, *, settings, **kwargs):
        if state["analyze_error"]:
            raise state["analyze_error"]
        state["analyzed"].append(company.symbol)
        return TechnicalReport(score=66.0, label="Constructive")

    def decide(stocks, facts_by_symbol, market, settings):
        ordered = sorted(stocks, key=lambda s: -s.fundamental.score)
        for rank, stock in enumerate(ordered, start=1):
            stock.verdict = StockVerdict(rating="watchlist", rating_label="Watchlist", rank=rank)
        best = ordered[0]
        return FinalVerdict(winner=best.company.symbol, winner_name=best.company.name,
                            winner_is_target=best.company.is_target, headline=f"Best pick: {best.company.symbol}",
                            ranking=[RankEntry(symbol=s.company.symbol, name=s.company.name, rank=i)
                                     for i, s in enumerate(ordered, start=1)])

    monkeypatch.setattr(engine.peers, "resolve_query", resolve_query)
    monkeypatch.setattr(engine.peers, "discover_peers", discover_peers)
    monkeypatch.setattr(engine.peers, "suggest", lambda text, provider: [SymbolSuggestion(symbol="AMD", name="AMD")])
    monkeypatch.setattr(engine, "load_company", fake_load_company)
    monkeypatch.setattr(engine, "load_market", lambda provider, companies=(): load_fixture("_market"))
    monkeypatch.setattr(engine.fundamentals, "build_facts", build_facts)
    monkeypatch.setattr(engine.fundamentals, "score_fundamentals", score_fundamentals)
    monkeypatch.setattr(engine.valuation, "evaluate", lambda *a, **k: ValuationReport(score=55.0, label="Fair"))
    monkeypatch.setattr(engine.technicals, "analyze", analyze)
    monkeypatch.setattr(engine.technicals, "build_chart",
                        lambda company, market, technical=None, **k: ChartData(symbol=company.symbol,
                                                                                currency=company.profile.currency))
    monkeypatch.setattr(engine.verdict, "summarize_market", lambda market: MarketSummary(regime="neutral",
                                                                                         regime_label="Neutral"))
    monkeypatch.setattr(engine.verdict, "assess_risk", lambda *a, **k: RiskReport(risk_score=40.0, label="Moderate"))
    monkeypatch.setattr(engine.verdict, "build_card",
                        lambda company, facts, market, *, is_target=False, peer_reason=None: CompanyCard(
                            symbol=company.symbol, name=company.profile.name, exchange=company.profile.exchange,
                            market=company.profile.market, currency=company.profile.currency,
                            financial_currency=company.profile.financial_currency, price=company.price,
                            is_target=is_target, peer_reason=peer_reason))
    monkeypatch.setattr(engine.verdict, "compare",
                        lambda stocks, facts: Comparison(symbols=[s.company.symbol for s in stocks]))
    monkeypatch.setattr(engine.verdict, "decide", decide)
    state["provider"] = FakeProvider()
    return state


def scan(state, query="AMD", **settings):
    return engine.run_scan(query, settings=ScanSettings(**settings), provider=state["provider"])


# ------------------------------------------------------------------------------------------- engine
def test_gate_is_strictly_above_threshold(wired):
    result = scan(wired)
    status = {s.company.symbol: s.technical_status for s in result.stocks}
    assert status == {"AMD": "analysed", "NVDA": "analysed", "AVGO": "forced", "INTC": "forced"}   # 70.0 does NOT pass
    assert sorted(wired["analyzed"]) == ["AMD", "AVGO", "INTC", "NVDA"]  # chart prices for every stock
    by_symbol = {s.company.symbol: s for s in result.stocks}
    assert by_symbol["AVGO"].technical is not None and "not above 70" in by_symbol["AVGO"].technical_note
    assert "information only" in by_symbol["AVGO"].technical_note
    assert by_symbol["AMD"].technical is not None and by_symbol["AMD"].technical_note is None
    # the engine overrides whatever the scoring module claimed about the gate
    for stock in result.stocks:
        assert stock.fundamental.gate_threshold == 70.0
        assert stock.fundamental.passed_gate == (stock.fundamental.score > 70.0)
        assert stock.chart is not None                                   # charts exist even when gated


def test_force_technicals_is_still_accepted_and_changes_nothing(wired):
    plain, forced = scan(wired), scan(wired, force_technicals=True)
    assert [s.technical_status for s in forced.stocks] == [s.technical_status for s in plain.stocks]
    assert [s.verdict.rank for s in forced.stocks] == [s.verdict.rank for s in plain.stocks]
    below = next(s for s in forced.stocks if s.company.symbol == "INTC")
    assert below.technical is not None and below.fundamental.passed_gate is False


def test_chart_prices_below_the_bar_do_not_change_the_ranking(wired):
    from nrscanner.verdict.decide import TECH_GATED, technical_readiness
    result = scan(wired)
    for stock in result.stocks:
        if not stock.fundamental.passed_gate:
            assert technical_readiness(stock) == TECH_GATED          # as if no chart analysis had run
    assert all(s.fundamental.passed_gate for s in result.stocks if s.verdict.rank <= 2)


def test_custom_gate_threshold(wired):
    result = scan(wired, gate_threshold=85.0)
    assert {s.company.symbol for s in result.stocks if s.technical_status == "analysed"} == {"NVDA"}


def test_result_structure_and_peer_reasons(wired):
    result = scan(wired, "amd")
    assert result.resolution.symbol == "AMD" and result.target.company.is_target
    assert [s.company.symbol for s in result.peers] == ["NVDA", "AVGO", "INTC"]
    assert result.peers[0].company.peer_reason == "NVDA competes with AMD"
    assert [p.symbol for p in result.peer_selection] == ["NVDA", "AVGO", "INTC"]
    assert result.verdict.winner == "NVDA" and not result.verdict.winner_is_target
    assert result.comparison.symbols[0] == "AMD" and result.peer_note is None
    assert result.timings["total"] >= 0 and set(result.timings) >= {"resolve", "data", "peers", "analysis", "verdict"}
    assert result.target.data_quality.label == "High"
    json.loads(result.model_dump_json())                                 # serialisable end to end


def test_unloadable_and_non_equity_peers_are_dropped(wired):
    wired["peers"] = ["NVDA", "SPY", "AVGO", "AMD"]          # an ETF and the target itself sneak in
    wired["missing"] = {"NVDA"}
    result = scan(wired)
    assert [s.company.symbol for s in result.peers] == ["AVGO"]
    assert any("NVDA" in w for w in result.warnings) and any("SPY" in w for w in result.warnings)
    assert result.peer_note and "Only 1" in result.peer_note
    assert [p.symbol for p in result.peer_selection] == ["AVGO"]


def test_no_peers_at_all(wired):
    wired["peers"] = []
    result = scan(wired)
    assert result.peers == [] and "No comparable competitors" in result.peer_note
    assert result.verdict.winner == "AMD"


@pytest.mark.parametrize("symbol,code", [("SPY", "not_equity"), ("NVDA.TO", "not_equity")])
def test_non_companies_are_refused(wired, symbol, code):
    with pytest.raises(ScanFailure) as caught:
        scan(wired, symbol)
    assert caught.value.code == code and symbol.split(".")[0] in caught.value.message


def test_unknown_symbol_and_empty_query(wired):
    wired["missing"] = {"ZZZZ"}
    with pytest.raises(ScanFailure) as caught:
        scan(wired, "zzzz")
    assert caught.value.code == "not_found" and caught.value.status == 404
    assert caught.value.suggestions and caught.value.suggestions[0].symbol == "ZZZZ.TO"
    with pytest.raises(ScanFailure):
        scan(wired, "   ")


def test_technical_bug_degrades_unless_strict(wired, monkeypatch):
    wired["analyze_error"] = ValueError("boom")
    result = scan(wired)
    amd = result.target
    assert amd.technical is None and amd.technical_status == "unavailable" and "ValueError" in amd.technical_note
    monkeypatch.setenv("NRSCANNER_STRICT", "1")
    with pytest.raises(ValueError):
        scan(wired)


def test_progress_is_monotonic_and_complete(wired):
    seen = []
    engine.run_scan("AMD", settings=ScanSettings(), provider=wired["provider"],
                    progress=lambda stage, label, pct: seen.append((stage, pct)))
    stages = [stage for stage, _ in seen]
    assert stages[0] == "resolve" and stages[-1] == "done" and seen[-1][1] == 100
    for expected in ("data", "peers", "peer_data", "market", "fundamentals", "valuation", "technicals", "verdict"):
        assert expected in stages
    percents = [pct for _, pct in seen]
    assert percents == sorted(percents)

    def broken(stage, label, pct):
        raise RuntimeError("sink died")
    assert engine.run_scan("AMD", settings=ScanSettings(), provider=wired["provider"], progress=broken)


# ---------------------------------------------------------------------------------------------- API
@pytest.fixture
def client(wired):
    return TestClient(api.create_app(provider=wired["provider"]))


def parse_sse(text):
    events = []
    for block in text.strip().split("\n\n"):
        lines = [line for line in block.split("\n") if line and not line.startswith(":")]
        if not lines:
            continue
        fields = dict(line.split(": ", 1) for line in lines)
        events.append((fields["event"], json.loads(fields["data"])))
    return events


def test_health_and_search(client, monkeypatch):
    assert client.get("/api/health").json()["status"] == "ok"
    assert client.get("/api/search", params={"q": "am"}).json()[0]["symbol"] == "AMD"
    assert client.get("/api/search", params={"q": "  "}).json() == []
    monkeypatch.setattr(engine, "suggest", lambda text, provider=None: (_ for _ in ()).throw(RuntimeError("x")))
    assert client.get("/api/search", params={"q": "am"}).json() == []


def test_scan_endpoint_success_and_result_cache(client, wired):
    first = client.get("/api/scan", params={"q": "AMD"})
    assert first.status_code == 200 and first.json()["resolution"]["symbol"] == "AMD"
    analysed = list(wired["analyzed"])
    again = client.get("/api/scan", params={"q": " amd "})                   # same scan: served from cache
    assert again.json() == first.json() and wired["analyzed"] == analysed
    forced = client.get("/api/scan", params={"q": "AMD", "force_technicals": "true"})   # different settings
    assert forced.json()["settings"]["force_technicals"] is True and len(wired["analyzed"]) > len(analysed)
    assert forced.json()["target"]["entry"]["headline"]


def test_scan_endpoint_clamps_settings(client):
    body = client.get("/api/scan", params={"q": "AMD", "risk_pct": 5, "account_size": -3}).json()
    assert body["settings"]["risk_pct"] == 0.10 and body["settings"]["account_size"] == 100.0


@pytest.mark.parametrize("query,status,code", [("NVDA.TO", 422, "not_equity"), ("ZZZZ", 404, "not_found")])
def test_scan_endpoint_maps_failures(client, wired, query, status, code):
    wired["missing"] = {"ZZZZ"}
    response = client.get("/api/scan", params={"q": query})
    assert response.status_code == status
    assert response.json()["code"] == code and response.json()["query"] == query


def test_scan_endpoint_reports_bugs_as_internal(client, monkeypatch):
    monkeypatch.setattr(engine, "run_scan", lambda *a, **k: (_ for _ in ()).throw(KeyError("oops")))
    response = client.get("/api/scan", params={"q": "AMD"})
    assert response.status_code == 500 and response.json()["code"] == "internal"
    assert client.get("/api/scan").status_code == 422                        # q is required


def test_stream_emits_progress_then_result(client):
    response = client.get("/api/scan/stream", params={"q": "AMD"})
    assert response.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(response.text)
    kinds = [kind for kind, _ in events]
    assert kinds[0] == "progress" and kinds[-1] == "result" and kinds.count("result") == 1
    percents = [data["pct"] for kind, data in events if kind == "progress"]
    assert percents == sorted(percents) and percents[-1] == 100
    assert {"stage", "label", "pct"} <= set(events[0][1])
    assert events[-1][1]["resolution"]["symbol"] == "AMD"


def test_stream_emits_error_event(client):
    events = parse_sse(client.get("/api/scan/stream", params={"q": "NVDA.TO"}).text)
    assert events[-1][0] == "error" and events[-1][1]["code"] == "not_equity"
    assert all(kind == "progress" for kind, _ in events[:-1])


# --------------------------------------------------------------------------------------------- ETFs
def test_etf_is_refused_as_a_company_but_names_the_fund(wired):
    with pytest.raises(ScanFailure) as caught:
        scan(wired, "SPY")
    assert caught.value.code == "not_equity" and caught.value.fund_symbol == "SPY"
    with pytest.raises(ScanFailure) as caught:
        scan(wired, "NVDA.TO")                                   # a depositary receipt is not a fund
    assert caught.value.fund_symbol is None


def test_etf_query_returns_the_fund_check(client, monkeypatch):
    calls = []

    def fake_analyze(symbol, provider, query="", progress=None, mood=None):
        calls.append(symbol)
        if progress:
            progress("data", f"{symbol} is an ETF", 20)
        return EtfReport(query=query, symbol=symbol, name="SPDR S&P 500 ETF Trust", answer="A solid, low-cost core holding")

    monkeypatch.setattr(api.etf, "analyze_etf", fake_analyze)
    body = client.get("/api/scan", params={"q": "SPY"}).json()
    assert body["kind"] == "etf" and body["symbol"] == "SPY" and body["answer"].startswith("A solid")
    assert client.get("/api/scan", params={"q": "spy"}).json() == body and calls == ["SPY"]     # cached
    events = parse_sse(client.get("/api/scan/stream", params={"q": "SPY", "risk_pct": 0.02}).text)
    assert events[-1][0] == "result" and events[-1][1]["kind"] == "etf"
    refused = client.get("/api/report.pdf", params={"q": "SPY"})
    assert refused.status_code == 422 and refused.json()["code"] == "not_equity"


def test_market_mood_endpoint_never_fails(client):
    body = client.get("/api/market-mood").json()                 # the fake provider has no prices
    assert body["label"] == "Unknown" and body["score"] is None and "unavailable" in body["headline"]
