"""The trust layer: official-filing cross-check, internal data checks, score range, second opinion,
track-record ledger. Everything runs offline: "official filings" are built from the recorded statements
(so they agree) and then deliberately corrupted to prove that disagreement is caught.
"""

from __future__ import annotations

import dataclasses
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from nrscanner import api, engine, trust
from nrscanner.fundamentals import build_facts, score_fundamentals
from nrscanner.fundamentals.statements import Statements
from nrscanner.models import PeerSelection, PriorScan, Resolution, ScanSettings
from nrscanner.report import render_pdf
from nrscanner.trust import checks as trust_checks
from nrscanner.trust import edgar, ledger as ledger_module, stability
from nrscanner.trust.edgar import EdgarClient, OfficialFacts, OfficialValue
from nrscanner.trust.opinion import second_opinion
from nrscanner.valuation import evaluate
from tests.conftest import EQUITY_SYMBOLS, load_fixture
from tests.test_analysis_fixtures import industry_for

ANNUAL = [("revenue", "revenue", "I", "Revenues"), ("net_income", "net_income", "I", "NetIncomeLoss"),
          ("operating_income", "operating_income_row", "I", "OperatingIncomeLoss"),
          ("total_assets", "total_assets", "B", "Assets"), ("equity", "equity_stockholders", "B", "StockholdersEquity"),
          ("ocf", "ocf", "C", "NetCashProvidedByUsedInOperatingActivities"),
          ("eps_diluted", "eps_diluted", "I", "EarningsPerShareDiluted")]


def mirror(company, **scale) -> OfficialFacts:
    """Official filings that say exactly what the recorded statements say, times ``scale[item]``."""
    st = Statements(company)
    column = st.fy_date("I", 0)
    fin = company.profile.financial_currency
    end, start, filed = column.date(), (column - pd.Timedelta(days=364)).date(), column.date() + timedelta(days=45)
    items: dict[str, list[OfficialValue]] = {}
    for item, yahoo_item, statement, tag in ANNUAL:
        col = column if statement != "B" else next(c for c in st.cols[("B", "A")] if abs((c - column).days) <= 6)
        value = st.cell(yahoo_item, "A", col)
        if value is None:
            continue
        items[item] = [OfficialValue(tag=tag, unit=f"{fin}/shares" if item == "eps_diluted" else fin,
                                     value=value * scale.get(item, 1.0), end=end,
                                     start=None if statement == "B" else start, form="10-K", filed=filed)]
    return OfficialFacts(available=True, cik=1, entity=company.profile.name, looked_up_as=company.symbol, items=items)


@pytest.fixture(scope="module")
def analysed(all_companies, market, industries):
    out = {}
    for symbol, company in all_companies.items():
        facts = build_facts(company, market)
        industry = industry_for(company, industries)
        valuation = evaluate(company, facts, market, industry=industry)
        out[symbol] = (company, facts, valuation, score_fundamentals(company, facts, valuation), industry)
    return out


def assess(analysed, market, symbol, official=None, company=None):
    recorded, facts, valuation, fundamental, industry = analysed[symbol]
    return trust.assess(company or recorded, facts, fundamental, valuation, market, industry=industry, official=official)


def by_id(report):
    return {check.id: check for check in report.checks}


# ============================================================================== official cross-check
@pytest.mark.parametrize("symbol", ["MSFT", "KO", "JPM", "RY.TO", "O", "CNQ.TO"])
def test_matching_filings_are_confirmed(analysed, market, symbol):
    company = analysed[symbol][0]
    report = assess(analysed, market, symbol, mirror(company))
    official = [c for c in report.checks if c.group == "official"]
    assert len(official) >= 5 and all(c.status == "pass" for c in official), [(c.id, c.status) for c in official]
    assert report.official.available and report.official.form == "10-K" and report.official.period
    assert not report.blocking and report.level in ("high", "medium")
    data = report.points[0]
    assert data.id == "data" and data.answer.startswith("Yes") and "official" in data.answer


def test_one_figure_far_from_the_filing_fails_but_does_not_block(analysed, market):
    company = analysed["MSFT"][0]
    report = assess(analysed, market, "MSFT", mirror(company, net_income=1.30))
    check = by_id(report)["official_net_income"]
    assert check.status == "fail" and not check.critical and "does not agree" in check.detail
    assert not report.blocking and report.level == "low" and "caution" in report.headline
    assert report.points[0].tone == "negative"


def test_two_core_figures_far_from_the_filing_block_the_answer(analysed, market):
    company = analysed["MSFT"][0]
    report = assess(analysed, market, "MSFT", mirror(company, net_income=1.30, total_assets=0.70))
    failed = {c.id for c in report.checks if c.critical}
    assert failed == {"official_net_income", "official_total_assets"}
    assert report.blocking and report.level == "blocked" and report.blocking_reason
    assert report.label == "Do not rely on this" and report.headline.startswith("Do not act")


def test_small_gaps_are_notes_and_one_sales_definition_gap_does_not_block(analysed, market):
    company = analysed["MSFT"][0]
    close = by_id(assess(analysed, market, "MSFT", mirror(company, equity=1.03)))["official_equity"]
    assert close.status == "warn" and "Close, but not identical" in close.detail
    # Sales 12% apart on their own is a definition (royalties, excise tax), as with Canadian Natural: a note.
    report = assess(analysed, market, "MSFT", mirror(company, revenue=0.88))
    sales = by_id(report)["official_revenue"]
    assert sales.status == "warn" and "more than one way" in sales.detail and not sales.critical
    assert not report.blocking and report.level in ("high", "medium")
    # Far enough apart and it is no longer "another definition" - but one figure alone still does not block.
    report = assess(analysed, market, "MSFT", mirror(company, revenue=0.60))
    assert by_id(report)["official_revenue"].status == "fail" and not report.blocking and report.level == "low"
    # Sales AND profit both far from the filing: the data set itself is wrong.
    report = assess(analysed, market, "MSFT", mirror(company, revenue=0.88, net_income=1.30))
    assert report.blocking and {c.id for c in report.checks if c.critical} == {"official_revenue", "official_net_income"}
    # Banks, insurers and property companies state revenue in several legitimate ways: never a core gap.
    bank = analysed["JPM"][0]
    report = assess(analysed, market, "JPM", mirror(bank, revenue=0.60, net_income=1.30))
    assert by_id(report)["official_revenue"].status == "warn" and not report.blocking


def test_operating_profit_is_judged_on_yahoos_adjustments(analysed, market):
    company = analysed["MSFT"][0]
    near = by_id(assess(analysed, market, "MSFT", mirror(company, operating_income=0.95)))["official_operating_income"]
    far = by_id(assess(analysed, market, "MSFT", mirror(company, operating_income=0.60)))["official_operating_income"]
    assert near.status == "pass" and "in line" in near.title
    assert far.status == "warn" and "one-off" in far.detail and not far.critical


def test_no_official_data_is_said_plainly_and_caps_the_level(analysed, market):
    report = assess(analysed, market, "MSFT", OfficialFacts(reason="no SEC filings were found for this ticker"))
    assert not report.official.available and not [c for c in report.checks if c.group == "official"]
    assert report.level != "high" and "could not be checked against official filings" in report.headline
    assert report.points[0].tone == "neutral" and "one source" in report.points[0].text
    assert assess(analysed, market, "MSFT", None).official.reason == "the cross-check was not run"


def test_filings_for_another_year_or_currency_are_not_compared(analysed, market):
    company = analysed["MSFT"][0]
    official = mirror(company)
    for values in official.items.values():
        for value in values:
            value.unit = value.unit.replace("USD", "EUR")
    report = assess(analysed, market, "MSFT", official)
    assert not report.official.available and "no USD figures" in report.official.reason


def test_split_since_the_filing_is_allowed_for(analysed, market):
    company = analysed["MSFT"][0]
    st = Statements(company)
    split = dataclasses.replace(company, splits=pd.Series([10.0], index=[st.fy_date("I", 0) + pd.Timedelta(days=30)]))
    official = mirror(company, eps_diluted=10.0)                 # the filing still shows pre-split earnings per share
    checks, _ = trust_checks.official_checks(split, Statements(split), official)
    eps = next(c for c in checks if c.id == "official_eps_diluted")
    assert eps.status == "pass" and "10-for-1" in eps.detail
    unsplit, _ = trust_checks.official_checks(company, st, official)
    assert next(c for c in unsplit if c.id == "official_eps_diluted").status == "fail"


# ================================================================================== internal checks
@pytest.mark.parametrize("symbol", EQUITY_SYMBOLS)
def test_recorded_companies_pass_the_internal_checks(analysed, market, symbol):
    report = assess(analysed, market, symbol)
    failed = [c for c in report.checks if c.status == "fail"]
    assert not failed, [(c.id, c.detail) for c in failed]
    assert report.checks_run >= 8 and report.checks_passed <= report.checks_run
    assert all(c.title and c.detail for c in report.checks)


def test_broken_data_is_caught(analysed, market):
    company, facts, _valuation, fundamental, _industry = analysed["MSFT"]

    def run(broken):
        return {c.id: c for c in trust_checks.internal_checks(broken, Statements(broken), facts, fundamental.coverage)}

    balance = company.balance_q.copy()
    balance.loc["Total Assets"] = balance.loc["Total Assets"] * 2.0
    check = run(dataclasses.replace(company, balance_q=balance))["balance"]
    assert check.status == "fail" and check.critical and "does not add up" in check.title

    stale = run(dataclasses.replace(company, prices=company.prices.iloc[:-30]))["price"]
    assert stale.status == "fail" and stale.critical and "out of date" in stale.title

    quote = run(dataclasses.replace(company, info={**company.info, "currentPrice": company.price * 3}))["price"]
    assert quote.status == "fail" and "disagree" in quote.title

    bad_cap = run(dataclasses.replace(company, info={**company.info, "marketCap": company.info["marketCap"] * 2}))["market_value"]
    assert bad_cap.status == "fail" and not bad_cap.critical

    no_fx = run(dataclasses.replace(load_fixture("TSM"), fx_fin_to_trade=None))["currency"]
    assert no_fx.status == "fail" and no_fx.critical

    later = dataclasses.replace(company, as_of=company.as_of + timedelta(days=300))
    assert run(later)["statements"].status == "fail"


def test_critical_internal_failure_blocks(analysed, market):
    company = analysed["MSFT"][0]
    balance = company.balance_q.copy()
    balance.loc["Total Assets"] = balance.loc["Total Assets"] * 2.0
    report = assess(analysed, market, "MSFT", mirror(company), company=dataclasses.replace(company, balance_q=balance))
    assert report.blocking and "balance sheet" in report.blocking_reason.lower()


# ====================================================================================== score range
@pytest.mark.parametrize("symbol", EQUITY_SYMBOLS)
def test_score_range_is_consistent(analysed, market, symbol):
    _company, _facts, _valuation, fundamental, _industry = analysed[symbol]
    assert stability.rescore_with_weights(fundamental, {}) == pytest.approx(fundamental.score, abs=0.05)
    score_range = assess(analysed, market, symbol).score_range
    assert score_range.low <= fundamental.score <= score_range.high
    assert 0.04 <= score_range.price_move <= 0.20 and score_range.high - score_range.low < 15
    gate = score_range.gate
    expected = ("clear_pass" if score_range.low > gate else "clear_fail" if score_range.high <= gate
                else "borderline_pass" if fundamental.score > gate else "borderline_fail")
    assert score_range.state == expected and score_range.text and len(score_range.drivers) == 3


def test_repricing_and_forecast_stripping_leave_the_original_alone(all_companies):
    company = all_companies["MSFT"]
    cheaper = stability.repriced(company, 0.9)
    assert cheaper.price == pytest.approx(company.price * 0.9) and cheaper.market_cap == pytest.approx(company.market_cap * 0.9)
    assert cheaper.info["enterpriseValue"] == pytest.approx(company.info["enterpriseValue"] - 0.1 * company.info["marketCap"])
    bare = stability.without_forecasts(company)
    assert bare.earnings_estimate is None and bare.price_targets == {} and "forwardPE" not in bare.info
    assert company.earnings_estimate is not None and "forwardPE" in company.info and company.price_targets


def test_a_cheaper_share_never_scores_worse(analysed, market):
    for symbol in ("MSFT", "KO", "JPM", "CNQ.TO"):
        company, _facts, _valuation, fundamental, industry = analysed[symbol]
        down = stability._rerun(stability.repriced(company, 0.85), market, industry, (), 70.0)
        up = stability._rerun(stability.repriced(company, 1.15), market, industry, (), 70.0)
        assert down >= fundamental.score - 0.05 >= up - 0.1, symbol


# =================================================================================== second opinion
def test_second_opinion_stances(analysed):
    company, _facts, valuation, fundamental, _industry = analysed["MSFT"]
    agree = second_opinion("MSFT", "USD", fundamental, valuation)
    assert agree.available and agree.stance == "agree" and agree.analysts >= 3 and "view, not a forecast" in agree.text
    failing = fundamental.model_copy(update={"passed_gate": False})
    assert second_opinion("MSFT", "USD", failing, valuation).stance == "disagree"
    assert second_opinion("MSFT", "USD", failing, valuation, borderline=True).stance == "mixed"
    thin = valuation.model_copy(update={"analyst_targets": valuation.analyst_targets.model_copy(update={"analysts": 2})})
    none = second_opinion("MSFT", "USD", fundamental, thin)
    assert not none.available and none.stance == "none" and "Fewer than three" in none.text
    sell = valuation.model_copy(update={"analyst_targets": valuation.analyst_targets.model_copy(update={"recommendation_mean": 4.2})})
    assert second_opinion("MSFT", "USD", fundamental, sell).stance == "disagree"
    assert second_opinion("MSFT", "USD", failing, sell).stance == "agree"


# ============================================================================================ EDGAR
PAYLOAD = {"entityName": "MICROSOFT CORP", "facts": {
    "us-gaap": {
        "Revenues": {"units": {"USD": [
            {"start": "2025-07-01", "end": "2026-06-30", "val": 100, "form": "10-K", "filed": "2026-07-29"},
            {"start": "2026-07-01", "end": "2026-09-30", "val": 30, "form": "10-Q", "filed": "2026-10-28"},
            {"start": "2015-07-01", "end": "2016-06-30", "val": 50, "form": "10-K", "filed": "2016-07-29"}]}},
        "Assets": {"units": {"USD": [{"end": "2026-06-30", "val": 900, "form": "10-K", "filed": "2026-07-29"},
                                      {"end": "2026-09-30", "val": 950, "form": "10-Q", "filed": "2026-10-28"}]}}},
    "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [{"end": "2026-10-22", "val": 7000, "form": "10-Q"}]}}}}}


def test_company_facts_are_parsed_into_periods():
    items, shares = edgar.parse_company_facts(PAYLOAD, since=date(2020, 1, 1))
    assert len(items["revenue"]) == 2 and shares[0].value == 7000
    official = OfficialFacts(available=True, cik=789019, items=items, shares=shares)
    assert [v.value for v in official.annual("revenue", date(2026, 6, 30))] == [100]
    assert [v.value for v in official.quarter("revenue", date(2026, 9, 30))] == [30]
    assert official.annual("revenue", date(2025, 6, 30)) == [] and official.latest_balance_date() == date(2026, 9, 30)
    assert "CIK=0000789019" in official.url


def test_ticker_collisions_are_refused():
    assert edgar.lookup_candidates("SHOP.TO") == ["SHOP"] and edgar.lookup_candidates("BRK-B") == ["BRK-B", "BRK-A", "BRK"]
    assert edgar.lookup_candidates("T.TO") == ["TU"] and edgar.lookup_candidates("RCI-B.TO") == ["RCI-B", "RCI-A", "RCI"]
    assert edgar.same_company("Microsoft Corporation", "MICROSOFT CORP")
    assert edgar.same_company("Royal Bank of Canada", "ROYAL BANK OF CANADA")
    assert not edgar.same_company("TELUS Corporation", "AT&T INC.")           # T.TO vs T
    assert not edgar.same_company("Loblaw Companies Limited", "LOEWS CORP")   # L.TO vs L


def test_edgar_client_never_raises_and_explains(all_companies):
    msft, telus_like = all_companies["MSFT"], all_companies["CSU.TO"]
    client = EdgarClient(None, lookup_cik=lambda s: 789019, fetch_json=lambda cik: PAYLOAD)
    found = client.load(msft)
    assert found.available and found.entity == "MICROSOFT CORP" and found.items["revenue"]
    wrong = client.load(telus_like)                               # the ticker maps to a different company
    assert not wrong.available and "different company" in wrong.reason
    absent = EdgarClient(None, lookup_cik=lambda s: None).load(telus_like)
    assert not absent.available and "does not file with the US regulator" in absent.reason

    def offline(cik):
        raise TimeoutError("no network")
    down = EdgarClient(None, lookup_cik=lambda s: 789019, fetch_json=offline).load(msft)
    assert not down.available and "could not be reached" in down.reason
    assert edgar.USER_AGENT.startswith("nrscanner/") and "@" not in edgar.USER_AGENT, "no personal details in requests"


# ================================================================================ engine and report
class Official:
    """Stands in for EdgarClient: every company's filings agree with its statements, except ``wrong``."""

    def __init__(self, wrong=None):
        self.wrong = wrong or {}

    def load(self, company):
        return mirror(company, **self.wrong.get(company.symbol, {}))


@pytest.fixture
def scan(monkeypatch, industries, tmp_path):
    class Provider:
        def screen_industry(self, key, region="us", size=60):
            return industries.get((key, region)) or industries.get((key, "us"))

    def run(target, peers=(), official=None, ledger=None, **settings):
        monkeypatch.setenv("NRSCANNER_STRICT", "1")
        monkeypatch.setattr(engine.peers, "resolve_query", lambda q, p: Resolution(query=q, symbol=q.upper()))
        monkeypatch.setattr(engine.peers, "discover_peers", lambda c, p, n=3: (
            [PeerSelection(symbol=s, name=s, reason=f"{s} competes with {c.symbol}") for s in peers], None))
        monkeypatch.setattr(engine, "load_company", lambda s, p, **k: load_fixture(s))
        monkeypatch.setattr(engine, "load_market", lambda p, companies=(): load_fixture("_market"))
        return engine.run_scan(target, settings=ScanSettings(**settings), provider=Provider(),
                               official=official or Official(), ledger=ledger)
    return run


def test_scan_carries_a_trust_report_for_every_company(scan):
    result = scan("MSFT", ["AAPL", "KO"])
    for stock in result.stocks:
        assert stock.trust is not None and stock.trust.official.available and len(stock.trust.points) == 4
        assert [p.id for p in stock.trust.points] == ["data", "score", "opinion", "record"]
    plain = result.plain
    assert plain.trust_level == "high" and plain.trust_label == "High" and plain.answer.startswith("Yes")
    assert "official filings" in plain.trust_headline and "SEC" in plain.trust_source and plain.trust_source_url
    assert plain.score_low <= plain.score <= plain.score_high and "Likely range" in plain.score_range_text
    assert len(plain.trust_checks) >= 15 and len(plain.evidence) == 3 and any("Not proven" in e for e in plain.evidence)
    assert render_pdf(result)[:5] == b"%PDF-"


def test_blocked_data_withholds_the_answer_everywhere(scan):
    wrong = {"MSFT": {"net_income": 1.4, "total_assets": 0.6}}
    result = scan("MSFT", ["AAPL", "KO"], official=Official(wrong))
    stock, plain = result.target, result.plain
    assert stock.fundamental.passed_gate and stock.trust.blocking, "the business scores well; the data does not check out"
    assert stock.verdict.rating == "unverified" and stock.verdict.tone == "negative"
    assert result.verdict.winner != "MSFT" and any("failed a basic check" in c for c in result.verdict.caveats)
    assert plain.answer.startswith("Can't say") and plain.answer_tone == "negative" and plain.trust_level == "blocked"
    assert "No trade plan" in plain.plan_title and not any(s.title.startswith("1. Buy") for s in plain.plan_steps)
    me = next(p for p in plain.peers if p.is_target)
    assert not me.reliable and me.one_liner == "Data problem — no answer"
    assert render_pdf(result)[:5] == b"%PDF-"


def test_borderline_scores_are_never_a_plain_yes_or_no(scan):
    seen = set()
    for symbol in ("AAPL", "AMD", "JPM", "CSU.TO"):
        result = scan(symbol, [])
        state = result.target.trust.score_range.state
        assert state.startswith("borderline"), f"{symbol}: the recorded score sits on the pass mark"
        seen.add(state)
        plain = result.plain
        assert plain.answer.startswith(("Borderline", "Maybe")) and plain.answer_tone == "neutral", plain.answer
        assert plain.trust_level != "high" and "pass mark" in plain.trust_headline
        assert next(p for p in plain.peers if p.is_target).borderline
        assert result.target.verdict.rating != "strong_buy_candidate"
    assert seen == {"borderline_pass", "borderline_fail"}
    firm = scan("MSFT", []).plain
    assert firm.answer.startswith("Yes") and not next(p for p in firm.peers if p.is_target).borderline


def test_a_slow_cross_check_is_skipped_not_waited_for(scan, monkeypatch):
    import time

    class Slow:
        def load(self, company):
            time.sleep(1.0)
            return mirror(company)

    monkeypatch.setattr(engine, "OFFICIAL_TIMEOUT_SECONDS", 0.1)
    started = time.monotonic()
    result = scan("KO", [], official=Slow())
    assert time.monotonic() - started < 0.9
    official = result.target.trust.official
    assert not official.available and "took too long" in official.reason
    assert result.plain.trust_level != "high" and "could not be checked" in result.plain.trust_headline


def test_price_gap_is_stated_from_the_right_base(scan):
    """"X% above our estimate" is measured from the estimate (price / estimate - 1), not from the price."""
    told_apart = 0
    for symbol in ("MSFT", "KO", "RY.TO", "CNQ.TO", "TSM", "LLY"):
        result = scan(symbol, [])
        fair = result.target.valuation.fair_value
        if not (fair and fair.reliable):
            continue
        gap = abs(fair.price / fair.base - 1.0)
        side = "above" if fair.price > fair.base else "below"
        assert f"{gap * 100:.0f}% {side} our estimate" in result.plain.price_check, (symbol, result.plain.price_check)
        assert "run cautious" in result.plain.price_check
        told_apart += round(gap * 100) != round(abs(fair.upside_pct) * 100)
    assert told_apart >= 1, "at least one recorded company separates the right base from the wrong one"


# =========================================================================================== ledger
def bars(closes, start="2026-01-01", highs=None, lows=None):
    index = pd.bdate_range(start, periods=len(closes))
    close = pd.Series(closes, index=index, dtype=float)
    return pd.DataFrame({"Open": close, "High": highs if highs is not None else close, "Low": lows if lows is not None else close,
                         "Close": close, "AdjClose": close, "Volume": 1e6}, index=index)


def test_ledger_keeps_the_first_call_of_the_day(scan, tmp_path):
    book = trust.Ledger(tmp_path / "ledger.db")
    first = scan("MSFT", ["AAPL"], ledger=book)
    assert book.count() == 2 and book.count("MSFT") == 1
    assert first.plain.history_text == "" and first.target.trust.history.count == 0
    assert "2 call" not in first.target.trust.points[3].text and "0 calls written down" in first.target.trust.points[3].text
    scan("MSFT", ["AAPL", "KO"], ledger=book)
    assert book.count() == 3, "a second scan the same day adds only companies not yet recorded"
    row = next(r for r in book.calls() if r["symbol"] == "MSFT")
    assert row["score"] == first.target.fundamental.score and row["answer"] == first.plain.answer and row["passed"] == 1
    assert row["gate_state"] == "clear_pass" and row["trust_level"] == "high" and row["benchmark"] == "^GSPC"
    assert (row["entry"] is not None) == bool(first.target.technical.plan.has_entry)
    assert book.prior("MSFT", "2099-01-01")[0].score == first.target.fundamental.score
    assert book.prior("MSFT", first.as_of.date().isoformat()) == []


def test_history_says_what_changed():
    prior = [PriorScan(date="2026-11-02", price=100.0, score=74.0, answer="A good company — but wait before buying")]
    text = trust.history_text("MSFT", "USD", prior, 77.0, 95.0, "Yes — worth buying, at the right price")
    assert "November 2, 2026" in text and "the score was 74" in text and "$100.00" in text
    assert "up 3 points to 77" in text and "down 5.0%" in text and "The answer has changed" in text
    same = trust.history_text("MSFT", "USD", prior, 74.2, 100.0, prior[0].answer)
    assert "the score is unchanged" in same and "The answer has changed" not in same
    assert trust.history_text("MSFT", "USD", [], 77.0, 95.0, "x") == ""


def test_review_grades_calls_against_the_market(tmp_path):
    book = trust.Ledger(tmp_path / "ledger.db")
    rows = [("2026-01-05", "WIN", 1, 80.0, 100.0, None, None, None, None),
            ("2026-01-05", "LOSE", 0, 40.0, 50.0, None, None, None, None),
            ("2026-03-02", "NEW", 1, 75.0, 10.0, None, None, None, None)]
    with book._connect() as db:
        for day, symbol, passed, score, price, action, entry, stop, tp1 in rows:
            db.execute("INSERT INTO calls (day, recorded_at, symbol, name, currency, price, score, passed, answer, benchmark, "
                       "plan_action, entry, stop, tp1) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (day, day, symbol, symbol, "USD", price, score, passed, "said", "^GSPC", action, entry, stop, tp1))
    n = 50                                                         # business days from 2026-01-01 to 2026-03-11
    series = {"WIN": bars([100.0] * 3 + [120.0] * (n - 3)), "LOSE": bars([50.0] * 3 + [45.0] * (n - 3)),
              "NEW": bars([10.0] * n), "^GSPC": bars([1000.0] * 3 + [1050.0] * (n - 3))}
    record = trust.review(book, series.__getitem__, today=date(2026, 3, 11))
    assert record.calls == 3 and record.graded == 2 and record.since == "2026-01-05"
    passed = next(g for g in record.groups if g.id == "passed")
    failed = next(g for g in record.groups if g.id == "failed")
    assert passed.avg_return == pytest.approx(0.20) and passed.avg_market == pytest.approx(0.05) and passed.beat_market == 1.0
    assert failed.avg_return == pytest.approx(-0.10) and failed.avg_excess == pytest.approx(-0.15) and failed.beat_market == 0.0
    assert "2 calls graded" in record.headline and "far too few" in record.notes[0]
    fresh = next(c for c in record.recent if c.symbol == "NEW")
    assert not fresh.graded and fresh.days == 9
    empty = trust.review(trust.Ledger(tmp_path / "empty.db"), series.__getitem__)
    assert empty.calls == 0 and "No track record yet" in empty.headline

    def unreachable(symbol):
        raise ConnectionError(symbol)
    assert trust.review(book, unreachable, today=date(2026, 3, 11)).graded == 0, "no prices: nothing graded, nothing raised"


def test_buy_plans_are_replayed_with_the_stop_first():
    flat = [100.0] * 30
    lows, highs = list(flat), list(flat)
    lows[3] = 94.0                                                 # dips to the buy price on day 3
    highs[8] = 112.0                                               # reaches the target on day 8
    frame = bars(flat, highs=highs, lows=lows)
    assert ledger_module.grade_plan(frame, 0, "buy_limit_pullback", 95.0, 90.0, 110.0) == "filled, target reached"
    lows[5] = 89.0                                                 # ... but the stop is hit first
    assert ledger_module.grade_plan(bars(flat, highs=highs, lows=lows), 0, "buy_limit_pullback", 95.0, 90.0, 110.0) == "filled, stopped out"
    assert ledger_module.grade_plan(bars(flat), 0, "buy_limit_pullback", 95.0, 90.0, 110.0) == "never filled"
    assert ledger_module.grade_plan(bars(flat[:5]), 0, "buy_limit_pullback", 95.0, 90.0, 110.0) == "open"
    both = bars(flat, highs=[100.0, 112.0] + flat[2:], lows=[100.0, 89.0] + flat[2:])
    assert ledger_module.grade_plan(both, 0, "buy_limit_pullback", 95.0, 90.0, 110.0) == "filled, stopped out"
    breakout = bars(flat, highs=[100.0, 100.0, 106.0, 112.0] + flat[4:])
    assert ledger_module.grade_plan(breakout, 0, "buy_stop_breakout", 105.0, 98.0, 110.0) == "filled, target reached"


def test_track_record_endpoint(scan, monkeypatch, industries, tmp_path):
    scan("MSFT", ["AAPL"])                                         # installs the fixture-backed patches

    class Provider:
        def screen_industry(self, key, region="us", size=60):
            return industries.get((key, region)) or industries.get((key, "us"))

        def bars(self, symbol, period="10y"):
            return load_fixture(symbol).prices if symbol in EQUITY_SYMBOLS else bars([100.0] * 300, start="2026-01-01")

    book = trust.Ledger(tmp_path / "ledger.db")
    client = TestClient(api.create_app(provider=Provider(), ledger=book))
    before = client.get("/api/track-record").json()
    assert before["calls"] == 0 and "No track record yet" in before["headline"]
    scanned = client.get("/api/scan", params={"q": "MSFT"})
    assert scanned.status_code == 200 and scanned.json()["target"]["trust"]["score_range"]["state"] == "clear_pass"
    after = client.get("/api/track-record").json()
    assert after["calls"] == 2 and after["graded"] == 0 and {c["symbol"] for c in after["recent"]} == {"MSFT", "AAPL"}
    off = TestClient(api.create_app(provider=Provider())).get("/api/track-record").json()
    assert off["calls"] == 0 and "switched off" in off["headline"]


# ================================================================================ everyday wording
JARGON = ("SMA", "RSI", "pivot_zone", "regime", "R:R", "rvol", "long entry", "structure repairs", "ATR", "retest")


@pytest.mark.parametrize("symbol", EQUITY_SYMBOLS)
def test_the_beginners_plan_has_no_chart_jargon(scan, symbol):
    result = scan(symbol, [], force_technicals=True)
    plain = result.plain
    text = " ".join([plain.plan_title, plain.plan_intro] + [f"{s.title} {s.text}" for s in plain.plan_steps])
    found = [word for word in JARGON if word in text]
    assert not found, f"{symbol}: {found} in: {text}"
    plan = result.target.technical.plan
    if not plan.has_entry and plan.triggers:
        assert plan.triggers_plain, "every wait condition has an everyday version"
        assert len(plan.triggers_plain) <= len(plan.triggers)


def test_best_pick_never_contradicts_the_scores(scan):
    result = scan("JPM", ["RY.TO", "TD.TO"])
    plain, verdict = result.plain, result.verdict
    assert plain.plan_title.startswith(("Only just passes", "An optional plan")), plain.plan_title
    if verdict.winner and not verdict.winner_is_target:
        winner = next(s for s in result.stocks if s.company.symbol == verdict.winner)
        if round(winner.fundamental.score) <= round(result.target.fundamental.score):
            assert "is no higher than" in plain.best_pick and "with a score of" not in plain.best_pick


# ====================================================================================== key prices
@pytest.mark.parametrize("symbol", EQUITY_SYMBOLS)
def test_key_prices_are_ordered_and_worded_for_their_status(scan, symbol):
    result = scan(symbol, [], force_technicals=True)
    plan, plain = result.target.technical.plan, result.plain
    ladder = plan.ladder
    labels = [level.label for level in plain.levels]
    text = " ".join([plain.levels_title, plain.levels_intro] + [f"{lv.label} {lv.note}" for lv in plain.levels])
    assert not [word for word in JARGON if word in text], text
    if ladder is None:
        assert not plan.has_entry
        assert not plain.levels or (plain.levels_title.startswith("Prices to watch — no buy price")
                                    and any(lb.startswith(("Support", "Resistance")) for lb in labels))
        return
    prices = [t.price for t in ladder.targets]
    assert ladder.stop < ladder.buy_low <= ladder.buy <= ladder.buy_high < prices[0] < prices[1] < prices[2], symbol
    assert ladder.stop_pct == pytest.approx((ladder.buy - ladder.stop) / ladder.buy)
    assert labels[0] == "Today's price" and "Stop-loss (sell if it falls to)" in labels
    assert [lb for lb in labels if lb.startswith("Take profit")] == ["Take profit 1", "Take profit 2", "Take profit 3"]
    assert any("top buying above" in lb for lb in labels), "the report always says where to stop buying"
    for word in (fmt_price(ladder.stop, plan.currency), fmt_price(prices[0], plan.currency)):
        assert any(word in lv.price for lv in plain.levels)
    if plan.has_entry:
        assert ladder.status == "live" and plain.levels_title == "Key prices for this plan"
        assert ladder.buy == plan.entry and ladder.stop == plan.stop and prices == [t.price for t in plan.targets]
    else:
        assert plan.entry is None and plan.stop is None and not plan.targets, "a wait is never an order"
        assert ladder.status in ("pending", "indicative") and ladder.note and plain.levels_tone == "neutral"
        assert ("not a buy signal" in plain.levels_title) == (ladder.status == "indicative")
        assert "Not a" in plain.levels_intro and "place a buy order at" not in text


def fmt_price(value, currency):
    from nrscanner import fmt
    return fmt.price(value, currency)


def test_key_prices_are_left_out_when_there_is_no_chart_analysis(scan):
    gated = scan("KO", [])                                         # below the pass mark: chart prices, for information
    assert not gated.target.fundamental.passed_gate and gated.target.technical is not None
    assert gated.target.entry.state == "below_bar" and gated.plain.levels and gated.plain.levels_title
    wrong = {"MSFT": {"net_income": 1.4, "total_assets": 0.6}}
    blocked = scan("MSFT", [], official=Official(wrong))
    assert blocked.target.trust.blocking and blocked.plain.levels == [], "no prices on data that failed its checks"
    assert blocked.target.entry.state == "none" and blocked.target.entry.rows == []
    assert render_pdf(gated)[:5] == b"%PDF-" and render_pdf(scan("NVDA", [], force_technicals=True))[:5] == b"%PDF-"


def test_reference_levels_say_which_rule_they_break(scan):
    seen = set()
    for symbol in EQUITY_SYMBOLS:
        ladder = scan(symbol, [], force_technicals=True).target.technical.plan.ladder
        if ladder is None or ladder.status != "indicative":
            continue
        seen.add(symbol)
        assert ladder.note.startswith("Not a buy signal")
        first = ladder.targets[0]
        if "possible loss of more than" in ladder.note:
            assert ladder.stop_pct > 0.10
        if "times the amount at risk" in ladder.note:
            assert first.reward_risk < 2.0
    assert len(seen) >= 3, "the recorded data holds several companies whose nearest support is not a trade"
