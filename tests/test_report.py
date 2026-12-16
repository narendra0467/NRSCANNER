"""The beginner's report: plain-English content and the PDF download."""

from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from nrscanner import api, engine
from nrscanner.models import EtfReport, PeerSelection, Resolution, ScanSettings
from nrscanner.report import build_plain_report, render_pdf
from nrscanner.report.pdf import safe
from tests.conftest import load_fixture

# A Python None / NaN printed into a sentence. ("None of the companies ..." is ordinary English.)
LEAKS = re.compile(r"\bNone\b(?! of the)|\bnan\b|\bNaN\b|\binf\b|\{|\}")


@pytest.fixture
def offline(monkeypatch, industries):
    """Run the real engine on recorded data: scan(target, peers, **settings) -> ScanResult."""
    class Provider:
        def screen_industry(self, key, region="us", size=60):
            return industries.get((key, region)) or industries.get((key, "us"))

    def scan(target, peers=(), **settings):
        monkeypatch.setenv("NRSCANNER_STRICT", "1")
        monkeypatch.setattr(engine.peers, "resolve_query", lambda q, p: Resolution(query=q, symbol=q.upper()))
        monkeypatch.setattr(engine.peers, "discover_peers", lambda c, p, n=3: (
            [PeerSelection(symbol=s, name=s, reason=f"{s} competes with {c.symbol}") for s in peers], None))
        monkeypatch.setattr(engine, "load_company", lambda s, p, **k: load_fixture(s))
        monkeypatch.setattr(engine, "load_market", lambda p, companies=(): load_fixture("_market"))
        return engine.run_scan(target, settings=ScanSettings(**settings), provider=Provider())
    return scan


def all_text(plain) -> str:
    parts = [plain.answer, plain.answer_reason, plain.score_text, plain.what_it_does or "", plain.price_check,
             plain.plan_title, plain.plan_intro, plain.best_pick, *plain.good, *plain.watch_out]
    parts += [f"{r.question} {r.rating} {r.explanation}" for r in plain.report_card]
    parts += [f"{s.title} {s.text}" for s in plain.plan_steps]
    parts += [f"{p.symbol} {p.name} {p.price_view} {p.one_liner}" for p in plain.peers]
    return "\n".join(parts)


@pytest.mark.parametrize("target,peers", [("MSFT", ["AAPL", "LLY", "COST"]), ("AMD", ["NVDA", "AVGO", "INTC"]),
                                          ("RIVN", ["GME", "WEED.TO"]), ("RY.TO", ["TD.TO", "MFC.TO", "JPM"]),
                                          ("O", ["ENB.TO"]), ("CNQ.TO", []), ("SHOP.TO", ["CSU.TO"]), ("TSM", ["NVDA"])])
def test_plain_report_is_complete_and_clean(offline, target, peers):
    result = offline(target, peers)
    plain = result.plain
    assert plain is not None and plain.symbol == target
    assert plain.answer and plain.answer_reason and plain.score_text and plain.plan_title and plain.plan_intro
    assert plain.answer_tone in ("positive", "neutral", "negative")
    assert len(plain.report_card) == 7 and all(r.question.endswith("?") and r.explanation for r in plain.report_card)
    assert len(plain.peers) == len(peers) + 1 and sum(p.is_target for p in plain.peers) == 1
    assert plain.glossary and plain.disclaimer
    text = all_text(plain)
    assert not LEAKS.search(text), f"raw value leaked into the plain report: {LEAKS.search(text).group(0)!r}"
    assert "  " not in plain.answer_reason
    payload = result.model_dump_json()
    assert "NaN" not in payload and json.loads(payload)["plain"]["symbol"] == target


def test_plain_report_matches_the_scan(offline):
    result = offline("MSFT", ["AAPL", "LLY", "COST"])
    plain, stock = result.plain, result.target
    plan = stock.technical.plan
    assert stock.fundamental.passed_gate and plan.has_entry
    assert plain.passed and plain.answer_tone == "positive" and plain.answer.startswith("Yes")
    steps = {s.title: s.text for s in plain.plan_steps}
    assert f"{plan.entry:,.2f}" in steps["1. Buy price"]
    assert f"{plan.stop:,.2f}" in steps["2. Safety exit (stop-loss)"]
    for target in plan.targets:
        assert f"{target.price:,.2f}" in steps["3. Take profit"]
    assert f"{plan.position.shares:,} shares" in steps["4. How much to buy"]
    assert f"{stock.fundamental.score:.0f} out of 100" in plain.score_text

    gated = offline("AMD", ["NVDA", "AVGO", "INTC"])
    assert not gated.target.fundamental.passed_gate
    assert not gated.plain.passed and gated.plain.plan_title.startswith("Below our quality bar")
    assert gated.plain.plan_tone != "positive" and not gated.plain.answer.startswith("Yes")
    assert "did not pass our quality check" in gated.plain.plan_intro
    entry = gated.target.entry                     # the entry price is shown whatever the score, and says so
    assert entry.state == "below_bar" and entry.price and "does not recommend" in entry.status
    assert gated.verdict.winner and gated.verdict.winner in gated.plain.best_pick

    weak = offline("RIVN", ["GME"])
    assert weak.plain.answer_tone == "negative" and weak.plain.answer.startswith("No")
    assert "None of the companies" in weak.plain.best_pick


@pytest.mark.parametrize("target,peers", [("MSFT", ["AAPL", "LLY"]), ("AMD", ["NVDA"]), ("RIVN", []), ("RY.TO", ["TD.TO"])])
def test_pdf_renders(offline, target, peers):
    result = offline(target, peers)
    pdf = render_pdf(result)
    assert pdf[:5] == b"%PDF-" and pdf.rstrip().endswith(b"%%EOF") and len(pdf) > 6000
    assert render_pdf(result, build_plain_report(result))[:5] == b"%PDF-"


def test_pdf_survives_a_sparse_result_and_hostile_text(offline):
    result = offline("CNQ.TO", [])
    result.target.chart = None                                       # no chart
    plain = build_plain_report(result)
    plain.name = 'Evil <script>alert(1)</script> & Co "™" 測試 →'
    plain.what_it_does = None
    plain.report_card, plain.plan_steps, plain.good, plain.watch_out, plain.glossary = [], [], [], [], []
    assert render_pdf(result, plain)[:5] == b"%PDF-"
    assert safe("a < b & c > d") == "a &lt; b &amp; c &gt; d"
    assert "?" in safe("測試") and safe(None) == "" and safe("A → B") == "A to B"


def test_pdf_endpoint(offline, monkeypatch, industries):
    offline("MSFT", ["AAPL"])                                        # installs the fixture-backed patches

    class Provider:
        def screen_industry(self, key, region="us", size=60):
            return industries.get((key, region)) or industries.get((key, "us"))

    monkeypatch.setattr(api.etf, "analyze_etf", lambda symbol, provider, query="", progress=None, mood=None:
                        EtfReport(query=query, symbol=symbol, name=symbol))
    client = TestClient(api.create_app(provider=Provider()))
    response = client.get("/api/report.pdf", params={"q": "MSFT"})
    assert response.status_code == 200 and response.headers["content-type"] == "application/pdf"
    assert re.fullmatch(r'attachment; filename="MSFT-stock-report-\d{4}-\d{2}-\d{2}\.pdf"', response.headers["content-disposition"])
    assert response.content[:5] == b"%PDF-"
    refused = client.get("/api/report.pdf", params={"q": "SPY"})
    assert refused.status_code == 422 and refused.json()["code"] == "not_equity"
    assert client.get("/api/report.pdf").status_code == 422


# ------------------------------------------------------------------------------------------ entry price
def _with_plan(stock, **changes):
    """A copy of ``stock`` whose trade plan has ``changes`` applied."""
    copy = stock.model_copy(deep=True)
    for key, value in changes.items():
        setattr(copy.technical.plan, key, value)
    return copy


def test_entry_price_is_the_plans_own_when_there_is_a_buy(offline):
    from nrscanner.report.plain import entry_price
    stock = offline("MSFT", ["AAPL"]).target
    plan, entry = stock.technical.plan, stock.entry
    assert stock.fundamental.passed_gate and plan.has_entry
    assert entry.state == "buy" and entry.tone == "positive" and entry.price == plan.entry
    assert f"{plan.entry:,.2f}" in entry.headline and "scanner's plan" in entry.status
    kinds = [r.kind for r in entry.rows]
    assert kinds[:3] == ["buy", "stop", "target"] and f"{plan.stop:,.2f}" in entry.rows[1].price
    assert entry_price(stock) == entry


def test_entry_price_on_a_wait_shows_the_buyers_prices_and_why_not_today(offline):
    from nrscanner.models import PriceLadder, PriceSignal, Target
    from nrscanner.report.plain import entry_price
    stock = offline("MSFT", ["AAPL"]).target
    last = stock.company.price
    ladder = PriceLadder(status="indicative", buy_low=last * 0.85, buy_high=last * 0.87, buy=last * 0.87,
                         stop=last * 0.70, stop_pct=0.195, targets=[Target(label="TP1", price=last * 1.02, gain_pct=0.17)],
                         note="Not a buy signal: the safety exit would sit 19% below the buy price.")
    reclaim = PriceSignal(kind="reclaim", price=last * 1.3, label="its 50-day average")
    waiting = _with_plan(stock, has_entry=False, action="wait", entry=None, stop=None, if_rises=None, ladder=ladder,
                         wait_plain="The share price has been falling for some time.", signals=[reclaim])
    entry = entry_price(waiting)
    assert entry.state == "wait" and entry.tone == "neutral" and entry.price == ladder.buy
    assert entry.status.startswith("The scanner itself says wait") and "19% below" in entry.status
    assert [r.kind for r in entry.rows] == ["buy", "stop", "target", "signal"]
    assert entry.rows[0].label == "Buy on a dip to" and "below today's" in entry.rows[0].note
    assert entry.rows[-1].label == "Or wait for a close above" and "50-day average" in entry.rows[-1].note

    no_ladder = _with_plan(waiting, ladder=None)
    found = entry_price(no_ladder)
    supports = [lv for lv in no_ladder.technical.levels if lv.kind == "support" and lv.price < last]
    if supports:
        assert found.headline.startswith("Possible entry near") and found.rows[0].kind == "support"
    no_ladder.technical.levels = [lv for lv in no_ladder.technical.levels if lv.kind != "support"]
    bare = entry_price(no_ladder)
    assert bare.headline == "No entry price yet" and bare.price is None and "no sensible place" in bare.status
    assert [r.kind for r in bare.rows] == ["signal"], "the way back in is still shown"


def test_entry_price_below_the_bar_is_information_and_never_a_recorded_call(offline):
    from nrscanner.report.plain import entry_price
    from nrscanner.trust.ledger import Ledger
    result = offline("MSFT", ["AAPL"])
    below = result.target.model_copy(deep=True)
    below.fundamental.passed_gate = False
    entry = entry_price(below)
    assert below.technical.plan.has_entry and entry.state == "below_bar" and entry.tone == "neutral"
    assert entry.price == below.technical.plan.entry and "does not recommend" in entry.status
    assert "information, not a buy" in entry.status
    row = Ledger._row(below, result, "2026-12-15", "2026-12-15T21:00:00+00:00")
    assert row[-4:] == (None, None, None, None), "a below-bar chart price is never written down as a buy call"
