"""One full scan: resolve -> data -> competitors -> facts -> valuation -> fundamental score ->
(gate) -> technical trade plan -> risk -> comparison -> verdict.

The engine only orchestrates. Every judgement lives in the module that owns it:

    peers          resolve_query, suggest, discover_peers          (network, via the provider)
    fundamentals   build_facts, score_fundamentals                 (pure)
    valuation      evaluate                                        (pure)
    technicals     analyze, build_chart                            (pure)
    trust          EdgarClient.load (network), assess (pure), Ledger (local file)
    ownership      analyze_ownership                               (pure)
    timing         load_timing                                     (network: monthly prices)
    verdict        build_card, assess_risk, summarize_market, compare, decide   (pure)

Failure policy: a problem the user can act on is a ``ScanFailure``. A bug while analysing a *peer*
drops that peer with a warning; a bug while analysing the *target* propagates (HTTP 500) — unless the
bug is in the technical stage, which degrades to ``technical_status="unavailable"``. Set
``NRSCANNER_STRICT=1`` (tests do) to make every such bug raise instead.
"""

from __future__ import annotations

import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Callable, Optional, Sequence

from nrscanner import fundamentals, peers, technicals, timing, trust, valuation, verdict
from nrscanner.data import DiskCache, SymbolNotFound, YahooProvider, load_company, load_market
from nrscanner.datatypes import CompanyData, IndustrySnapshot, MarketContext
from nrscanner.errors import ScanFailure
from nrscanner.facts import Facts
from nrscanner.ownership import analyze_ownership
from nrscanner.report.plain import build_plain_report, entry_price
from nrscanner.verdict.choose import choose
from nrscanner.models import (
    DataQuality,
    NewsItem,
    PeerSelection,
    ScanHistory,
    ScanResult,
    ScanSettings,
    StockAnalysis,
    SymbolSuggestion,
)

log = logging.getLogger("nrscanner.engine")

ProgressFn = Callable[[str, str, float], None]
MIN_INDUSTRY_ROWS = 8          # below this the home-region industry cross-section is too thin to rank against
OFFICIAL_TIMEOUT_SECONDS = 15.0   # the whole official-filings cross-check gets this long, for all companies together


def _strict() -> bool:
    return os.environ.get("NRSCANNER_STRICT", "").strip() not in ("", "0", "false", "False")


def suggest(text: str, provider: Optional[YahooProvider] = None) -> list[SymbolSuggestion]:
    """Autocomplete for the search box."""
    return peers.suggest(text, provider or YahooProvider(DiskCache()))


# ------------------------------------------------------------------------------------------ helpers
def _validate_target(company: CompanyData, query: str) -> None:
    """Refuse things that are not an analysable US / Canadian operating company."""
    profile = company.profile
    if profile.quote_type != "EQUITY":
        kind = {"ETF": "an ETF", "MUTUALFUND": "a mutual fund", "CRYPTOCURRENCY": "a cryptocurrency",
                "CURRENCY": "a currency pair", "FUTURE": "a futures contract", "INDEX": "an index",
                "OPTION": "an option"}.get(profile.quote_type, f"a {profile.quote_type.lower()}")
        raise ScanFailure("not_equity", f"{profile.symbol} ({profile.name}) is {kind}, not a company. "
                          "The scanner analyses the fundamentals of operating companies.", query,
                          fund_symbol=profile.symbol if profile.quote_type == "ETF" else None)
    if profile.is_cdr:
        raise ScanFailure("not_equity", f"{profile.symbol} is a Canadian Depositary Receipt of {profile.name}. "
                          "Search the company's own listing instead.", query)
    if profile.is_preferred:
        raise ScanFailure("not_equity", f"{profile.symbol} is a preferred share / warrant of {profile.name}, "
                          "not its common stock.", query)
    if profile.market not in ("US", "CA"):
        raise ScanFailure("unsupported_market", f"{profile.symbol} ({profile.name}) trades on "
                          f"{profile.exchange_name or profile.exchange}. Only US and Canadian listings are supported.",
                          query)
    if len(company.prices) == 0 and company.income_a.empty and company.income_q.empty:
        raise ScanFailure("data_unavailable", f"Yahoo Finance returned no price history and no financial "
                          f"statements for {profile.symbol}. Try again in a minute.", query)


def _industry_for(company: CompanyData, provider: YahooProvider) -> Optional[IndustrySnapshot]:
    """Industry cross-section in the company's own region; a thin Canadian industry falls back to the US."""
    key = company.profile.industry_key
    if not key:
        return None
    region = "ca" if company.profile.market == "CA" else "us"
    snapshot = provider.screen_industry(key, region)
    if region == "ca" and len(snapshot.quotes) < MIN_INDUSTRY_ROWS:
        fallback = provider.screen_industry(key, "us")
        if len(fallback.quotes) >= MIN_INDUSTRY_ROWS:
            return fallback
    return snapshot


def _data_quality(company: CompanyData, confidence: float) -> DataQuality:
    label = "High" if confidence >= 80 else ("Medium" if confidence >= 55 else "Low")
    return DataQuality(confidence=confidence, label=label, missing=sorted(company.errors),
                       notes=[f"{name}: {why}" for name, why in sorted(company.errors.items())])


def _news(company: CompanyData) -> list[NewsItem]:
    items = []
    for raw in company.news[:8]:
        title = raw.get("title")
        if title:
            items.append(NewsItem(title=str(title), publisher=raw.get("publisher"),
                                  published=raw.get("published"), url=raw.get("url")))
    return items


# --------------------------------------------------------------------------------------------- scan
def _official_client(provider: object) -> Optional[trust.EdgarClient]:
    """The official-filings cross-check runs for a real provider unless NRSCANNER_NO_OFFICIAL is set."""
    if os.environ.get("NRSCANNER_NO_OFFICIAL", "").strip() not in ("", "0", "false", "False"):
        return None
    return trust.EdgarClient.for_provider(provider) if isinstance(provider, YahooProvider) else None


def _chosen(queries: Sequence[str], target: CompanyData, provider: YahooProvider) -> list[PeerSelection]:
    """The companies you chose to compare, looked up the same way as a search. A fund or an unknown name stops
    the comparison with a message saying which one."""
    out: list[PeerSelection] = []
    seen = {target.symbol.upper()}
    for text in queries:
        text = (text or "").strip()
        if not text:
            continue
        try:
            found = peers.resolve_query(text, provider)
        except ScanFailure as failure:
            if failure.fund_symbol:            # never let a fund in the list turn the comparison into a fund check
                raise ScanFailure("not_equity", f"{text} is a fund. The comparison is for companies: remove it, or "
                                  "search it on its own for the fund check.", text) from failure
            raise ScanFailure(failure.code, f"{text}: {failure.message}", text, failure.suggestions) from failure
        if found.symbol.upper() in seen:
            continue
        seen.add(found.symbol.upper())
        out.append(PeerSelection(symbol=found.symbol, name=found.symbol, reason="You chose it for this comparison."))
    return out[:MAX_COMPARE]


MAX_COMPARE = 4              # companies besides the first in a comparison you set up


def run_scan(query: str, *, settings: Optional[ScanSettings] = None,
             provider: Optional[YahooProvider] = None,
             progress: Optional[ProgressFn] = None,
             official: Optional[trust.EdgarClient] = None,
             ledger: Optional[trust.Ledger] = None,
             compare_with: Optional[Sequence[str]] = None) -> ScanResult:
    """Scan ``query`` (a ticker or company name) and its top competitors. Raises ``ScanFailure``.

    ``official`` cross-checks the figures against company filings (defaults to SEC EDGAR for a real
    provider). ``ledger``, when given, supplies earlier scans of the company and records this one.
    ``compare_with`` replaces the competitors the scanner would find with companies you chose (tickers or
    names, at most MAX_COMPARE), and adds ``result.choice``: which one to choose and why."""
    settings = settings or ScanSettings()
    provider = provider or YahooProvider(DiskCache())
    official = official if official is not None else _official_client(provider)
    strict = _strict()
    timings: dict[str, float] = {}
    warnings: list[str] = []
    clock = time.perf_counter()

    def tick(stage: str, label: str, pct: float) -> None:
        if progress:
            try:
                progress(stage, label, pct)
            except Exception:  # noqa: BLE001 - a broken progress sink must not break the scan
                log.debug("progress callback failed", exc_info=True)

    def lap(name: str) -> None:
        nonlocal clock
        now = time.perf_counter()
        timings[name] = round(now - clock, 3)
        clock = now

    query = (query or "").strip()
    if not query:
        raise ScanFailure("not_found", "Type a ticker symbol or a company name.", query)

    # 1. resolve ------------------------------------------------------------------------------
    tick("resolve", f"Resolving {query}…", 3)
    try:
        resolution = peers.resolve_query(query, provider)
    except ScanFailure:
        raise
    except Exception as exc:  # noqa: BLE001 - network trouble while resolving
        log.exception("resolution failed for %r", query)
        raise ScanFailure("data_unavailable", f"Could not reach Yahoo Finance to look up {query!r} "
                          f"({type(exc).__name__}). Check your connection and try again.", query) from exc
    lap("resolve")

    # 2. target data --------------------------------------------------------------------------
    tick("data", f"Loading financials and price history for {resolution.symbol}…", 10)
    try:
        target = load_company(resolution.symbol, provider)
    except SymbolNotFound as exc:
        raise ScanFailure("not_found", f"Yahoo Finance has no quote for {resolution.symbol}.", query,
                          resolution.alternatives) from exc
    except Exception as exc:  # noqa: BLE001
        log.exception("data load failed for %s", resolution.symbol)
        raise ScanFailure("data_unavailable", f"Yahoo Finance did not return data for {resolution.symbol} "
                          f"({type(exc).__name__}). It may be throttling — try again in a minute.", query) from exc
    _validate_target(target, query)
    lap("data")

    # 3. competitors, or the companies you chose to compare ---------------------------------------
    if compare_with is not None:
        tick("peers", "Looking up the companies to compare…", 22)
        selections, peer_note = _chosen(compare_with, target, provider), None
        if not selections:
            raise ScanFailure("not_found", "Add at least one other company to compare with.", query)
    else:
        tick("peers", f"Finding the top competitors of {target.profile.name}…", 22)
        try:
            selections, peer_note = peers.discover_peers(target, provider, settings.peers)
        except Exception as exc:  # noqa: BLE001
            if strict:
                raise
            log.exception("peer discovery failed for %s", target.symbol)
            selections, peer_note = [], f"Competitor discovery failed ({type(exc).__name__}); showing the company alone."
        selections = [s for s in selections if s.symbol.upper() != target.symbol.upper()][: settings.peers]
    lap("peers")

    tick("peer_data", "Loading competitor data: " + (", ".join(s.symbol for s in selections) or "none"), 32)

    def load_peer(selection: PeerSelection) -> Optional[CompanyData]:
        try:
            company = load_company(selection.symbol, provider)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"Competitor {selection.symbol} could not be loaded ({type(exc).__name__}) and was dropped.")
            return None
        if not company.profile.is_operating_company or company.profile.market not in ("US", "CA"):
            warnings.append(f"Competitor {selection.symbol} is not an analysable common share and was dropped.")
            return None
        return company

    with ThreadPoolExecutor(max_workers=max(len(selections), 1)) as pool:
        loaded = list(pool.map(load_peer, selections))
    companies: list[CompanyData] = [target]
    reasons: dict[str, str] = {}
    kept: list[PeerSelection] = []
    for selection, company in zip(selections, loaded):
        if company is not None:
            companies.append(company)
            kept.append(selection)
            reasons[company.symbol] = selection.reason
    lap("peer_data")

    # 3b. the same figures from the companies' own filings, to check Yahoo against ---------------
    officials: dict[str, trust.OfficialFacts] = {}
    if official is not None:
        tick("verify", "Checking the numbers against official company filings…", 40)
        # A cross-check must never hold the scan up: whatever has not answered by the deadline is skipped.
        pool = ThreadPoolExecutor(max_workers=max(len(companies), 1))
        pending = {c.symbol: pool.submit(official.load, c) for c in companies}
        deadline = time.monotonic() + OFFICIAL_TIMEOUT_SECONDS
        for symbol, future in pending.items():
            try:
                officials[symbol] = future.result(timeout=max(deadline - time.monotonic(), 0.05))
            except Exception as exc:  # noqa: BLE001 - includes the timeout
                if strict and not isinstance(exc, TimeoutError):
                    raise
                officials[symbol] = trust.OfficialFacts(reason="the official-filings check took too long and was skipped")
        pool.shutdown(wait=False, cancel_futures=True)
    lap("verify")

    # 4. market backdrop ----------------------------------------------------------------------
    tick("market", "Loading market backdrop (benchmarks, VIX, rates, sector ETFs)…", 45)
    market: MarketContext = load_market(provider, companies)
    industries = {c.symbol: _industry_for(c, provider) for c in companies}
    lap("market")

    # 5. facts (needed for everyone before valuation, which compares against peers) -----------
    tick("fundamentals", "Computing financial facts and forensic checks…", 55)
    facts: dict[str, Facts] = {}
    for company in list(companies):
        try:
            facts[company.symbol] = fundamentals.build_facts(company, market)
        except Exception as exc:  # noqa: BLE001
            if strict or company is target:
                raise
            log.exception("facts failed for peer %s", company.symbol)
            warnings.append(f"Competitor {company.symbol} could not be analysed ({type(exc).__name__}) and was dropped.")
            companies.remove(company)
            kept = [s for s in kept if s.symbol != company.symbol]
    lap("facts")

    market_summary = verdict.summarize_market(market)

    # 6. per-stock analysis -------------------------------------------------------------------
    stocks: list[StockAnalysis] = []
    total = len(companies)
    for position, company in enumerate(list(companies)):
        is_target = company is target
        share = position / max(total, 1)
        try:
            tick("valuation", f"Valuing {company.symbol} (multiples, DCF, fair value)…", 60 + 24 * share)
            peer_facts = [facts[c.symbol] for c in companies if c is not company and c.symbol in facts]
            value = valuation.evaluate(company, facts[company.symbol], market,
                                       industry=industries.get(company.symbol), peer_facts=peer_facts)
            tick("fundamentals", f"Scoring fundamentals for {company.symbol}…", 60 + 24 * (share + 0.3 / total))
            fundamental = fundamentals.score_fundamentals(company, facts[company.symbol], value,
                                                          gate_threshold=settings.gate_threshold)
            risk = verdict.assess_risk(company, facts[company.symbol], market)
            card = verdict.build_card(company, facts[company.symbol], market, is_target=is_target,
                                      peer_reason=reasons.get(company.symbol))
        except Exception as exc:  # noqa: BLE001
            if strict or is_target:
                raise
            log.exception("analysis failed for peer %s", company.symbol)
            warnings.append(f"Competitor {company.symbol} could not be analysed ({type(exc).__name__}) and was dropped.")
            companies.remove(company)
            kept = [s for s in kept if s.symbol != company.symbol]
            continue

        # How far can this analysis be relied on? Never changes the score; may withhold a buy answer.
        trust_report = None
        try:
            trust_report = trust.assess(company, facts[company.symbol], fundamental, value, market,
                                        industry=industries.get(company.symbol), peer_facts=peer_facts,
                                        official=officials.get(company.symbol), gate=settings.gate_threshold)
        except Exception as exc:  # noqa: BLE001
            if strict:
                raise
            log.exception("trust assessment failed for %s", company.symbol)
            warnings.append(f"The reliability checks for {company.symbol} could not be run ({type(exc).__name__}).")

        # The gate is decided here and nowhere else: strictly above the threshold.
        passed = fundamental.score > settings.gate_threshold
        if fundamental.passed_gate != passed or fundamental.gate_threshold != settings.gate_threshold:
            fundamental = fundamental.model_copy(update={"passed_gate": passed,
                                                         "gate_threshold": settings.gate_threshold})

        # The chart plan runs for every stock, so every report can show an entry price. Below the bar it is
        # information only: it never makes the company a pick, never counts in the ranking and is never
        # written down as a call (verdict.decide and trust.ledger check the gate, not this status).
        technical = None
        status = "analysed" if fundamental.passed_gate else "forced"
        note = None if fundamental.passed_gate else (
            f"Fundamental score {fundamental.score:.1f} is not above {settings.gate_threshold:.0f}: the chart prices "
            "are shown for information only, not as a buy.")
        tick("technicals", f"Building the trade plan for {company.symbol}…", 60 + 24 * (share + 0.7 / total))
        try:
            technical = technicals.analyze(company, market, settings=settings, fundamental=fundamental,
                                           valuation=value, risk=risk, market_summary=market_summary)
        except Exception as exc:  # noqa: BLE001
            if strict:
                raise
            log.exception("technical analysis failed for %s", company.symbol)
            status, note = "unavailable", f"Technical analysis failed ({type(exc).__name__}); no trade plan."

        chart = None
        try:
            chart = technicals.build_chart(company, market, technical)
        except Exception:  # noqa: BLE001
            if strict:
                raise
            log.exception("chart failed for %s", company.symbol)

        stocks.append(StockAnalysis(
            company=card, fundamental=fundamental, valuation=value, technical=technical,
            technical_status=status, technical_note=note, risk=risk, chart=chart, news=_news(company),
            data_quality=_data_quality(company, fundamental.confidence), warnings=list(company.warnings),
            trust=trust_report,
        ))
    lap("analysis")

    # 7. comparison + verdict -----------------------------------------------------------------
    tick("verdict", "Comparing the companies and deciding…", 90)
    live_facts = {s.company.symbol: facts[s.company.symbol] for s in stocks}
    comparison = verdict.compare(stocks, live_facts)
    final = verdict.decide(stocks, live_facts, market_summary, settings)
    for stock in stocks:
        try:
            stock.entry = entry_price(stock)
        except Exception:  # noqa: BLE001 - the entry box must never cost the user the scan
            if strict:
                raise
            log.exception("entry price failed for %s", stock.company.symbol)
    lap("verdict")

    if compare_with is None and len(stocks) - 1 < settings.peers and not peer_note:
        found = len(stocks) - 1
        peer_note = (f"Only {found} genuine competitor{'s' if found != 1 else ''} could be analysed."
                     if found else "No comparable competitors could be analysed.")
    for name, why in market.errors.items():
        warnings.append(f"Market data: {name} — {why}")

    timings["total"] = round(sum(timings.values()), 3)
    result = ScanResult(
        resolution=resolution, as_of=datetime.now(timezone.utc), settings=settings,
        target=stocks[0], peers=stocks[1:],
        peer_selection=[s for s in kept if s.symbol in live_facts],
        peer_note=peer_note, comparison=comparison, verdict=final, market=market_summary,
        warnings=warnings, timings=timings,
    )
    if compare_with is not None:
        try:
            result.choice = choose(stocks, final)
        except Exception:  # noqa: BLE001 - the comparison table is still worth showing
            if strict:
                raise
            log.exception("choice failed for %s", resolution.symbol)
    try:
        result.plain = build_plain_report(result)
    except Exception:  # noqa: BLE001 - the plain-English summary must never cost the user the scan
        if strict:
            raise
        log.exception("plain report failed for %s", resolution.symbol)

    # 8. who is buying, and the timing picture, for the searched company --------------------------
    try:
        result.ownership = analyze_ownership(target)
    except Exception as exc:  # noqa: BLE001
        if strict:
            raise
        log.exception("ownership failed for %s", target.symbol)
        result.warnings.append(f"Insider and fund ownership could not be read ({type(exc).__name__}).")
    if hasattr(provider, "monthly"):                     # stand-in providers in tests have no monthly prices
        tick("timing", f"Measuring {target.symbol}'s price cycle and seasonal pattern…", 94)
        try:
            result.timing = timing.load_timing(target.symbol, provider, currency=target.profile.currency)
        except Exception as exc:  # noqa: BLE001
            if strict:
                raise
            log.exception("timing failed for %s", target.symbol)
            result.warnings.append(f"The price cycle and seasonal check could not be run ({type(exc).__name__}).")
    if ledger is not None:
        try:
            _remember(result, ledger)
        except Exception:  # noqa: BLE001 - a ledger that cannot be written must not cost the user the scan
            if strict:
                raise
            log.exception("track-record ledger failed for %s", resolution.symbol)
    tick("done", "Done", 100)
    return result


def _remember(result: ScanResult, ledger: trust.Ledger) -> None:
    """Attach what changed since the last scan of this company, then write this scan into the ledger."""
    target = result.target
    company = target.company
    day = result.as_of.astimezone(timezone.utc).date().isoformat()
    prior = ledger.prior(company.symbol, day)
    answer = result.plain.answer if result.plain else target.verdict.rating_label
    text = trust.history_text(company.symbol, company.currency, prior, target.fundamental.score, company.price, answer)
    recorded = ledger.count()
    if target.trust is not None:
        target.trust.history = ScanHistory(count=len(prior), prior=prior, text=text)
        for point in target.trust.points:
            if point.id == "record":
                point.text = (f"{point.text} The scanner keeps its own record: {recorded} call"
                              f"{'' if recorded == 1 else 's'} written down so far, each graded once it is "
                              f"{trust.ledger.MIN_DAYS} days old. See the track record page.")
    if result.plain is not None:
        result.plain.history_text = text
        if target.trust is not None:
            result.plain.trust_points = list(target.trust.points)
    ledger.record(result)
