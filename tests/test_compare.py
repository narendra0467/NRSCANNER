"""Comparing companies you chose (TSM vs NVDA): the same analysis on each, and "which one should I choose?".

Runs the real engine on recorded data, like tests/test_report.py.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from nrscanner import api, engine
from nrscanner.errors import ScanFailure
from nrscanner.models import PeerSelection, Resolution, ScanSettings
from nrscanner.verdict.choose import choose
from tests.conftest import load_fixture


@pytest.fixture
def compare(monkeypatch, industries):
    """compare(first, others) -> ScanResult, with the scanner's own competitor search switched off."""
    class Provider:
        def screen_industry(self, key, region="us", size=60):
            return industries.get((key, region)) or industries.get((key, "us"))

    def run(first, others, **settings):
        monkeypatch.setenv("NRSCANNER_STRICT", "1")
        monkeypatch.setattr(engine.peers, "resolve_query", lambda q, p: Resolution(query=q, symbol=q.strip().upper()))
        monkeypatch.setattr(engine.peers, "discover_peers", lambda c, p, n=3: pytest.fail("a comparison never searches for competitors"))
        monkeypatch.setattr(engine, "load_company", lambda s, p, **k: load_fixture(s))
        monkeypatch.setattr(engine, "load_market", lambda p, companies=(): load_fixture("_market"))
        return engine.run_scan(first, settings=ScanSettings(**settings), provider=Provider(), compare_with=others)
    return run


def test_a_comparison_analyses_exactly_the_companies_you_chose(compare):
    result = compare("TSM", ["nvda", "TSM", " NVDA "])               # repeats and the first company are dropped
    assert [s.company.symbol for s in result.stocks] == ["TSM", "NVDA"]
    assert result.peer_selection[0].reason.startswith("You chose") and result.peer_note is None
    assert all(s.entry is not None and s.technical is not None for s in result.stocks)
    assert result.choice is not None and result.plain is not None


def test_the_choice_agrees_with_the_verdict_and_explains_itself(compare):
    result = compare("TSM", ["NVDA"])
    choice, verdict = result.choice, result.verdict
    assert choice.pick == verdict.winner                                 # never a different answer from the report
    assert choice.pick in choice.headline and choice.summary
    questions = [r.question for r in choice.rows]
    assert questions[:2] == ["Which is the better business?", "Which is better priced?"]
    assert "Which has the better chart right now?" in questions and "Which is less risky to hold?" in questions
    for row in choice.rows:
        assert set(row.values) == {"TSM", "NVDA"} and row.text
        assert row.winner in (None, "TSM", "NVDA")
        assert (row.winner is None) == (row.margin in ("tie", "none"))
    business = choice.rows[0]
    best = max(result.stocks, key=lambda s: s.fundamental.score)
    if business.winner:
        assert business.winner == best.company.symbol and f"{best.fundamental.score:.0f}" in business.text
    pick = next(s for s in result.stocks if s.company.symbol == choice.pick)
    assert choice.buy_note.startswith(pick.entry.headline)
    assert any("not a forecast" in c for c in choice.caveats)
    assert "None" not in choice.summary and "nan" not in choice.summary.lower()


def test_close_clear_and_neither(compare):
    result = compare("TSM", ["NVDA"])
    stocks = result.stocks
    a, b = stocks
    # Both pass and the overall scores are a point apart: a close call.
    for s, composite, rank in ((a, 70.0, 1), (b, 69.0, 2)):
        s.fundamental.passed_gate, s.verdict.composite, s.verdict.rank = True, composite, rank
    close = choose(stocks, result.verdict)
    assert close.confidence == "close" and close.pick == a.company.symbol and "small margin" in close.headline
    # Only one passes: a clear choice, and the summary says why the other is out.
    b.fundamental.passed_gate = False
    clear = choose(stocks, result.verdict)
    assert clear.confidence == "clear" and clear.headline == f"Choose {a.company.symbol} over {b.company.symbol}"
    assert "below our pass mark" in clear.summary
    # Neither passes: no pick, but the stronger one is named and its prices are labelled.
    a.fundamental.passed_gate = False
    neither = choose(stocks, result.verdict)
    assert neither.pick is None and neither.confidence == "neither" and neither.lean == a.company.symbol
    assert "would buy none of them" in neither.summary and neither.headline.startswith("Neither passes")


def test_a_fund_in_the_list_is_refused_by_name(compare, monkeypatch):
    def resolve(q, p):
        if q.strip().upper() == "QQQ":
            raise ScanFailure("not_equity", "QQQ is an ETF.", q, fund_symbol="QQQ")
        return Resolution(query=q, symbol=q.strip().upper())

    with pytest.raises(ScanFailure) as failure:
        monkeypatch.setattr(engine.peers, "resolve_query", resolve)
        engine._chosen(["NVDA", "QQQ"], load_fixture("TSM"), provider=None)
    assert failure.value.code == "not_equity" and failure.value.fund_symbol is None
    assert "QQQ is a fund" in failure.value.message


def test_the_api_takes_the_list_and_keeps_comparisons_apart_from_scans(monkeypatch, tmp_path):
    from nrscanner.models import ScanResult
    from nrscanner.portfolio import PortfolioStore
    from nrscanner.timing.calls import TimingLedger
    from nrscanner.watchlist import WatchStore
    seen = []

    def fake_scan(query, *, settings, provider, progress=None, ledger=None, compare_with=None):
        seen.append((query, compare_with))
        raise ScanFailure("not_found", f"stopped after recording {query}", query)

    monkeypatch.setattr(engine, "run_scan", fake_scan)
    app = api.create_app(provider=object(), timing_ledger=TimingLedger(tmp_path / "t.db"),
                         watch=WatchStore(tmp_path / "w.json"), portfolio=PortfolioStore(tmp_path / "p.json"))
    client = TestClient(app)
    client.get("/api/scan", params={"q": "TSM", "with": "nvda, AMD,nvda"})
    client.get("/api/scan", params={"q": "TSM"})
    assert seen == [("TSM", ["NVDA", "AMD"]), ("TSM", None)]
    assert ScanResult.model_fields["choice"].default is None
    assert api._cache_key("TSM", ScanSettings(), ("NVDA",)) != api._cache_key("TSM", ScanSettings())
