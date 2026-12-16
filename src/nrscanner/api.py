"""HTTP API + static dashboard.

    GET /api/health
    GET /api/yahoo-check                  what Yahoo Finance allows from this computer, in plain words
    GET /api/search?q=...                 autocomplete (SymbolSuggestion[])
    GET /api/scan?q=...                   full scan (ScanResult | ScanError)
    GET /api/scan?q=TSM&with=NVDA,AMD     a comparison you set up: those companies instead of the scanner's
                                          competitors, plus ScanResult.choice (which one to choose, and why)
    GET /api/scan/stream?q=...            same scan as Server-Sent Events with progress
    GET /api/track-record                 every past call, graded against what happened next (TrackRecord)
    GET /api/market-mood                  fear-and-greed meter for the US stock market (MarketMood)
    GET /api/timing-scan                  market-wide cycle + seasonal scan (ScanJob; starts it when stale)
    POST /api/timing-scan                 run the market scan again now
    GET /api/timing-record                every timing call the scan has published, graded (TimingRecord)
    GET /api/screener/spec                screener filters and presets (ScreenerSpec)
    GET /api/screener?region=&sector=&sort=&offset=&<filter id>=<value>   (ScreenResult)
    POST /api/screener/scores             {symbols: [...]} -> {scores: {symbol: CompanyScore}, pending: n}
                                          (scores the missing ones in the background; poll until pending is 0)
    GET/POST /api/lists, DELETE /api/lists/{name}, POST/DELETE /api/lists/{name}/symbols[/{symbol}],
    GET /api/lists/{name}/view            watchlists with cycle, season and insider columns (WatchView)
    GET /api/portfolio                    your holdings, exposure, bad-year scenarios and alerts (PortfolioView)
    POST /api/portfolio/trades            {symbol, side, shares, price, date, note} -> PortfolioFile
    DELETE /api/portfolio/trades/{id}     -> PortfolioFile
    POST /api/portfolio/base              {base: "CAD" | "USD"} -> PortfolioFile
    GET /api/quote?symbol=                name, price, currency and kind of one symbol (Quote)
    GET /api/swings                       what to buy at the next open, every stock with a 2x fund, the tested plans
                                          (ScanJob holding a SwingScan; starts a scan when a session has closed since)
    POST /api/swings                      run the swing scan again now
    GET /api/swings/plan?target=&stop=&days=&bounce=&symbol=   an exit plan (percent) on every past dip (SwingPlanTest)
    GET /api/swings/record?mine=&target=&stop=&days=&bounce=   practice trades, graded (SwingRecord)

An ETF query (e.g. VFV.TO) answers /api/scan with an EtfReport (``"kind": "etf"``) instead of a ScanResult.
    GET /                                 the dashboard (web/static)

Scan parameters: q, force_technicals (bool), account_size (number), risk_pct (fraction, 0.01 = 1%).
"""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Iterator, Optional

from fastapi import Body, FastAPI, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from nrscanner import __version__, etf, screener
from nrscanner.data import DiskCache, YahooProvider
from nrscanner.errors import ScanFailure
from nrscanner.market_mood import load_mood
from nrscanner.portfolio import PortfolioStore, build_portfolio, quote
from nrscanner.models import MarketMood, ScanError, ScanResult, ScanSettings, SwingRecord, TimingRecord, TrackRecord
from nrscanner.swing.calls import SwingLedger, review_swings
from nrscanner.timing.calls import TimingLedger, review_timing
from nrscanner.trust import Ledger, review
from nrscanner.watchlist import WatchStore, build_view

log = logging.getLogger("nrscanner.api")
STATIC_DIR = Path(__file__).parent / "web" / "static"
RESULT_TTL_SECONDS = 120.0
TRACK_TTL_SECONDS = 600.0
MOOD_TTL_SECONDS = 600.0
TIMING_SCAN_KEY = "timing:scan:latest"
TIMING_SCAN_TTL = 7 * 86400.0           # a saved scan is shown (and refreshed) for up to a week
SWING_SCAN_KEY = "swing:scan:latest"
MAX_PLAN_TESTS = 48
MAX_CACHED_RESULTS = 32
SCORE_BATCH = 6                         # companies scored together (one market backdrop per batch)
SYMBOL_RE = re.compile(r"^[A-Z0-9^][A-Z0-9.\-=^]{0,14}$")

ProgressFn = Callable[[str, str, float], None]


class _NoCacheStatic(StaticFiles):
    """Static files that always revalidate, so a rebuilt dashboard shows up on reload."""

    async def get_response(self, path: str, scope: Any) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


class _ResultCache:
    """Small TTL cache so re-opening a scan (tab switch, Back) does not recompute it."""

    def __init__(self) -> None:
        self._items: dict[tuple, tuple[float, str]] = {}
        self._lock = threading.Lock()

    def get(self, key: tuple) -> Optional[str]:
        with self._lock:
            hit = self._items.get(key)
            if hit and time.time() - hit[0] < RESULT_TTL_SECONDS:
                return hit[1]
            self._items.pop(key, None)
            return None

    def put(self, key: tuple, payload: str) -> None:
        with self._lock:
            self._items[key] = (time.time(), payload)
            while len(self._items) > MAX_CACHED_RESULTS:
                self._items.pop(min(self._items, key=lambda k: self._items[k][0]))


def _settings(force_technicals: bool, account_size: float, risk_pct: float) -> ScanSettings:
    return ScanSettings(
        force_technicals=force_technicals,
        account_size=min(max(account_size, 100.0), 1e10),
        risk_pct=min(max(risk_pct, 0.0005), 0.10),
    )


def _cache_key(query: str, settings: ScanSettings, compare: Optional[tuple[str, ...]] = None) -> tuple:
    return (query.strip().upper(), settings.force_technicals, round(settings.account_size, 2),
            round(settings.risk_pct, 6), settings.gate_threshold, settings.peers, compare)


def _compare_list(text: str) -> Optional[tuple[str, ...]]:
    """``with=NVDA,AMD`` as a tuple of upper-case queries (None when empty: an ordinary scan)."""
    items = tuple(dict.fromkeys(part.strip().upper() for part in (text or "").split(",") if part.strip()))
    return items[:8] or None


def _sse(event: str, data: str) -> str:
    return f"event: {event}\ndata: {data}\n\n"


def _error(code: str, message: str, status: int) -> Response:
    return Response(content=ScanError(code=code, query="", message=message).model_dump_json(), status_code=status,
                    media_type="application/json")


def create_app(provider: Optional[YahooProvider] = None, ledger: Optional[Ledger] = None,
               timing_ledger: Optional[TimingLedger] = None, watch: Optional[WatchStore] = None,
               portfolio: Optional[PortfolioStore] = None, access_code: Optional[str] = None,
               backup: Any = None, swing_ledger: Optional[SwingLedger] = None,
               on_shutdown: Optional[Callable[[], None]] = None) -> FastAPI:
    """``ledger`` is the track record and ``timing_ledger`` the record of timing calls. The real app (no provider
    given) keeps both in the user's home folder; an app built around a stand-in provider records nothing unless
    they are passed. ``access_code`` asks every other device for that passcode (see nrscanner.access);
    ``backup`` is a running GitHubBackup whose state /api/backup reports; ``on_shutdown`` is called once when the
    server stops (the backup's last save)."""
    from nrscanner import engine                      # imported here so the API module stays import-light

    if provider is None:
        try:
            ledger = ledger or Ledger()
            timing_ledger = timing_ledger or TimingLedger()
            swing_ledger = swing_ledger or SwingLedger()
        except Exception:  # noqa: BLE001 - an unwritable home folder must not stop the dashboard
            log.exception("track-record ledger unavailable")
    watch = watch or WatchStore()
    portfolio = portfolio or PortfolioStore()
    provider = provider or YahooProvider(DiskCache())
    results = _ResultCache()
    track: dict[str, Any] = {"at": 0.0, "body": None, "calls": -1}
    track_lock = threading.Lock()
    mood_cache: dict[str, Any] = {"at": 0.0, "value": None}
    mood_lock = threading.Lock()

    def mood() -> MarketMood:
        """The market-mood meter, recomputed at most every 10 minutes."""
        with mood_lock:
            if mood_cache["value"] is None or time.time() - mood_cache["at"] > MOOD_TTL_SECONDS:
                mood_cache.update(value=load_mood(provider), at=time.time())
            return mood_cache["value"]

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        if on_shutdown is not None:
            on_shutdown()

    app = FastAPI(title="NR Stock Scanner", version=__version__, docs_url="/api/docs", redoc_url=None,
                  openapi_url="/api/openapi.json", lifespan=lifespan)

    def execute(query: str, settings: ScanSettings, progress: Optional[ProgressFn] = None,
                compare: Optional[tuple[str, ...]] = None) -> tuple[int, str]:
        """Run (or reuse) a scan, or a comparison when ``compare`` names other companies. Returns
        (http_status, json_body) and never raises."""
        key = _cache_key(query, settings, compare)
        cached = results.get(key)
        if cached is not None:
            if progress:
                progress("done", "Loaded from cache", 100.0)
            return 200, cached
        try:
            result: ScanResult = engine.run_scan(query, settings=settings, provider=provider, progress=progress,
                                                 ledger=ledger, compare_with=list(compare) if compare else None)
        except ScanFailure as failure:
            if not failure.fund_symbol or compare:
                if failure.fund_symbol:            # the first company of a comparison is a fund
                    failure = ScanFailure("not_equity", f"{query.strip()} is a fund. The comparison is for "
                                          "companies: remove it, or search it on its own for the fund check.", query)
                return failure.status, failure.to_model().model_dump_json()
            # An ETF: there are no company accounts to score, so run the fund check instead.
            # Fund checks are not written into the track record, which grades company calls.
            try:
                report = etf.analyze_etf(failure.fund_symbol, provider, query=query, progress=progress, mood=mood())
            except ScanFailure as fund_failure:
                return fund_failure.status, fund_failure.to_model().model_dump_json()
            except Exception as exc:  # noqa: BLE001
                log.exception("ETF check failed for %r", query)
                error = ScanError(code="internal", query=query,
                                  message=f"The fund check hit an unexpected error ({type(exc).__name__}: {exc}).")
                return 500, error.model_dump_json()
            payload = report.model_dump_json()
            results.put(key, payload)
            return 200, payload
        except Exception as exc:  # noqa: BLE001 - a bug: log it, tell the user plainly
            log.exception("scan failed for %r", query)
            error = ScanError(code="internal", query=query,
                              message=f"The scanner hit an unexpected error ({type(exc).__name__}: {exc}).")
            return 500, error.model_dump_json()
        payload = result.model_dump_json()
        results.put(key, payload)
        return 200, payload

    @app.get("/api/health")
    def health(request: Request) -> dict[str, Any]:
        out: dict[str, Any] = {"status": "ok", "version": __version__}
        build = os.environ.get("RENDER_GIT_COMMIT", "").strip()[:7]      # set by the host: the commit that is running
        if build:
            out["build"] = build
        from nrscanner.access import is_local
        if is_local(request):                     # lets `nrscan stop` on this computer find the process to stop
            out["pid"] = os.getpid()
        return out

    @app.get("/api/search")
    def search(q: str = Query("", max_length=80)) -> Response:
        text = q.strip()
        if not text:
            return JSONResponse([])
        try:
            suggestions = engine.suggest(text, provider=provider)
        except Exception:  # noqa: BLE001 - autocomplete must never error
            log.exception("search failed for %r", text)
            suggestions = []
        return JSONResponse([s.model_dump(mode="json") for s in suggestions[:8]])

    @app.get("/api/market-mood")
    def market_mood() -> Response:
        """Fear-and-greed meter for the US stock market (MarketMood)."""
        try:
            body = mood().model_dump_json()
        except Exception as exc:  # noqa: BLE001
            log.exception("market mood failed")
            body = MarketMood(headline=f"The market mood could not be measured ({type(exc).__name__}).").model_dump_json()
        return Response(content=body, media_type="application/json", headers={"Cache-Control": "no-store"})

    @app.get("/api/track-record")
    def track_record() -> Response:
        """Past calls graded against the prices that followed. Recomputed when a call is added, or every 10 minutes."""
        if ledger is None:
            body = TrackRecord(headline="The track record is switched off for this session.").model_dump_json()
            return Response(content=body, media_type="application/json")
        with track_lock:
            try:
                calls = ledger.count()
                fresh = track["body"] is not None and track["calls"] == calls and time.time() - track["at"] < TRACK_TTL_SECONDS
                if not fresh:
                    track.update(body=review(ledger, provider.bars).model_dump_json(), at=time.time(), calls=calls)
            except Exception as exc:  # noqa: BLE001
                log.exception("track record failed")
                error = ScanError(code="internal", query="", message=f"The track record could not be built ({type(exc).__name__}).")
                return Response(content=error.model_dump_json(), status_code=500, media_type="application/json")
            return Response(content=track["body"], media_type="application/json", headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------------------------------ market timing scan
    job: dict[str, Any] = {"state": "idle", "pct": 0.0, "label": "", "started_at": None, "error": None, "result": None}
    job_lock = threading.Lock()

    def saved_scan() -> Optional[str]:
        cache = getattr(provider, "cache", None)
        if cache is None:
            return None
        value = cache.get(TIMING_SCAN_KEY, TIMING_SCAN_TTL)
        return value if isinstance(value, str) else None

    def start_timing_scan() -> None:
        from nrscanner.timing.scan import run_timing_scan
        with job_lock:
            if job["state"] == "running":
                return
            job.update(state="running", pct=0.0, label="Starting…", error=None,
                       started_at=time.strftime("%Y-%m-%dT%H:%M:%S"))

        def progress(label: str, pct: float) -> None:
            job.update(label=label, pct=round(min(max(pct, job["pct"]), 100.0), 1))

        def work() -> None:
            try:
                scan_result = run_timing_scan(provider, progress=progress)
                payload = scan_result.model_dump_json()
                cache = getattr(provider, "cache", None)
                if cache is not None:
                    cache.set(TIMING_SCAN_KEY, payload)
                if timing_ledger is not None:
                    try:
                        timing_ledger.record(scan_result)
                    except Exception:  # noqa: BLE001 - the record must not cost the user the scan
                        log.exception("timing ledger failed")
                job.update(state="ready", result=payload, pct=100.0, label="Done")
            except Exception as exc:  # noqa: BLE001
                log.exception("timing scan failed")
                job.update(state="failed", error=f"The market scan failed ({type(exc).__name__}: {exc}).")

        threading.Thread(target=work, name="timing-scan", daemon=True).start()

    def job_body() -> str:
        head = {k: job[k] for k in ("state", "pct", "label", "started_at", "error")}
        if job["result"] and head["state"] != "running":
            head["state"] = "ready"
        return json.dumps(head)[:-1] + ', "result": ' + (job["result"] or "null") + "}"

    def record_saved(payload: str) -> None:
        """A scan from today that this process did not run itself (e.g. cached before a restart) is still written
        into the timing record; recording is idempotent, so a call is never stored twice."""
        if timing_ledger is None:
            return
        try:
            from nrscanner.models import TimingScan
            timing_ledger.record(TimingScan.model_validate_json(payload))
        except Exception:  # noqa: BLE001
            log.exception("timing ledger failed for a saved scan")

    @app.get("/api/timing-scan")
    def timing_scan_status() -> Response:
        """The latest market timing scan; starts a new one when there is none from today."""
        today = time.strftime("%Y-%m-%d", time.gmtime())
        if job["result"] is None:
            job["result"] = saved_scan()
            if job["result"] and f'"as_of":"{today}' in job["result"][:80]:
                record_saved(job["result"])
        stale = job["result"] is None or f'"as_of":"{today}' not in job["result"][:80]
        if stale and job["state"] not in ("running", "failed"):
            start_timing_scan()
        return Response(content=job_body(), media_type="application/json", headers={"Cache-Control": "no-store"})

    @app.post("/api/timing-scan")
    def timing_scan_run() -> Response:
        start_timing_scan()
        return Response(content=job_body(), media_type="application/json", headers={"Cache-Control": "no-store"})

    @app.get("/api/timing-record")
    def timing_record() -> Response:
        if timing_ledger is None:
            body = TimingRecord(headline="The timing record is switched off for this session.").model_dump_json()
        else:
            try:
                body = review_timing(timing_ledger, provider.bars).model_dump_json()
            except Exception as exc:  # noqa: BLE001
                log.exception("timing record failed")
                return _error("internal", f"The timing record could not be built ({type(exc).__name__}).", 500)
        return Response(content=body, media_type="application/json", headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------------------------------ swings (2x funds on momentum stocks)
    swing: dict[str, Any] = {"state": "idle", "pct": 0.0, "label": "", "started_at": None, "error": None, "result": None,
                             "as_of": "", "data": None}
    swing_lock = threading.Lock()
    swing_data_lock = threading.Lock()
    plan_tests: dict[tuple, str] = {}

    def record_swings(payload: str) -> None:
        if swing_ledger is None:
            return
        try:
            from nrscanner.models import SwingScan
            swing_ledger.record(SwingScan.model_validate_json(payload))
        except Exception:  # noqa: BLE001 - the record must not cost the user the scan
            log.exception("swing ledger failed")

    def start_swing_scan() -> None:
        from nrscanner.swing.scan import run_swing_scan
        with swing_lock:
            if swing["state"] == "running":
                return
            swing.update(state="running", pct=0.0, label="Starting…", error=None, started_at=time.strftime("%Y-%m-%dT%H:%M:%S"))

        def progress(label: str, pct: float) -> None:
            swing.update(label=label, pct=round(min(max(pct, swing["pct"]), 100.0), 1))

        def work() -> None:
            try:
                found, data = run_swing_scan(provider, progress=progress)
                payload = found.model_dump_json()
                cache = getattr(provider, "cache", None)
                if cache is not None:
                    cache.set(SWING_SCAN_KEY, payload)
                record_swings(payload)
                plan_tests.clear()
                swing.update(state="ready", result=payload, as_of=found.as_of, data=data, pct=100.0, label="Done")
            except Exception as exc:  # noqa: BLE001
                log.exception("swing scan failed")
                swing.update(state="failed", error=f"The swing scan failed ({type(exc).__name__}: {exc}).")

        threading.Thread(target=work, name="swing-scan", daemon=True).start()

    def swing_body() -> str:
        head = {k: swing[k] for k in ("state", "pct", "label", "started_at", "error")}
        if swing["result"] and head["state"] != "running":
            head["state"] = "ready"
        return json.dumps(head)[:-1] + ', "result": ' + (swing["result"] or "null") + "}"

    @app.get("/api/swings")
    def swings_status() -> Response:
        """The latest swing scan; starts a new one when a trading session has closed since it was made."""
        from nrscanner.swing.scan import is_stale
        if swing["result"] is None:
            cache = getattr(provider, "cache", None)
            saved = cache.get(SWING_SCAN_KEY, TIMING_SCAN_TTL) if cache is not None else None
            if isinstance(saved, str):
                try:
                    swing.update(result=saved, as_of=json.loads(saved).get("as_of", ""))
                    record_swings(saved)
                except ValueError:
                    swing.update(result=None, as_of="")
        if (swing["result"] is None or is_stale(swing["as_of"])) and swing["state"] not in ("running", "failed"):
            start_swing_scan()
        return Response(content=swing_body(), media_type="application/json", headers={"Cache-Control": "no-store"})

    @app.post("/api/swings")
    def swings_run() -> Response:
        start_swing_scan()
        return Response(content=swing_body(), media_type="application/json", headers={"Cache-Control": "no-store"})

    def swing_plan(target: float, stop: float, days: int, bounce: bool) -> Any:
        from nrscanner.swing.core import clean_plan
        return clean_plan(target / 100.0, stop / 100.0, days, bounce)

    @app.get("/api/swings/plan")
    def swings_plan(target: float = Query(0.0, ge=0, le=500), stop: float = Query(0.0, ge=0, le=95),
                    days: int = Query(10, ge=1, le=60), bounce: bool = False,
                    symbol: str = Query("", max_length=12)) -> Response:
        """An exit plan (target and stop in percent of the buy price) on every past dip, beside the tested plan."""
        from nrscanner.swing.scan import load_data, test_plan
        plan = swing_plan(target, stop, days, bounce)
        ticker = symbol.strip().upper()
        if ticker and not SYMBOL_RE.match(ticker):
            return _error("bad_request", "That does not look like a ticker.", 422)
        key = (swing["as_of"], plan, ticker)
        if key in plan_tests:
            return Response(content=plan_tests[key], media_type="application/json", headers={"Cache-Control": "no-store"})
        if swing["data"] is None and swing["state"] == "running":
            return _error("busy", "The swing scan is still loading prices. Try again when it has finished.", 409)
        try:
            with swing_data_lock:
                if swing["data"] is None:               # after a restart: rebuild from the cached prices
                    swing["data"] = load_data(provider)
                body = test_plan(swing["data"], plan, ticker or None).model_dump_json()
        except Exception as exc:  # noqa: BLE001
            log.exception("swing plan test failed")
            return _error("internal", f"The plan could not be tested ({type(exc).__name__}: {exc}).", 500)
        if len(plan_tests) >= MAX_PLAN_TESTS:
            plan_tests.pop(next(iter(plan_tests)))
        plan_tests[key] = body
        return Response(content=body, media_type="application/json", headers={"Cache-Control": "no-store"})

    @app.get("/api/swings/record")
    def swings_record(mine: bool = False, target: float = Query(0.0, ge=0, le=500), stop: float = Query(0.0, ge=0, le=95),
                      days: int = Query(10, ge=1, le=60), bounce: bool = False) -> Response:
        """Paper trades graded by the tested plan and, with ``mine``, by a plan of your own."""
        if swing_ledger is None:
            body = SwingRecord(headline="Practice trades are switched off for this session.").model_dump_json()
        else:
            try:
                yours = swing_plan(target, stop, days, bounce) if mine else None
                body = review_swings(swing_ledger, provider.bars, yours=yours).model_dump_json()
            except Exception as exc:  # noqa: BLE001
                log.exception("swing record failed")
                return _error("internal", f"The practice trades could not be graded ({type(exc).__name__}).", 500)
        return Response(content=body, media_type="application/json", headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------------------------------ screener
    @app.get("/api/screener/spec")
    def screener_spec() -> Response:
        return Response(content=screener.spec().model_dump_json(), media_type="application/json")

    @app.get("/api/screener")
    def screener_run(request: Request, region: str = "us", sector: Optional[str] = None,
                     sort: str = "score", offset: int = Query(0, ge=0, le=5000)) -> Response:
        values: dict[str, float] = {}
        for flt in screener.FILTERS:
            raw = request.query_params.get(flt.id)
            if raw not in (None, ""):
                try:
                    values[flt.id] = float(raw)
                except ValueError:
                    return _error("bad_request", f"{flt.label} must be a number.", 422)
        result = screener.run_screen(provider, values, region=region, sector=sector or None, sort=sort, offset=offset)
        return Response(content=result.model_dump_json(), media_type="application/json")

    # ------------------------------------------------------------------------------ fundamentals scores
    from nrscanner.rank import SCORE_TTL, cached_score, score_symbols
    scoring: dict[str, Any] = {"queue": [], "busy": set(), "done": {}, "running": False}
    scoring_lock = threading.Lock()

    def scoring_worker() -> None:
        while True:
            with scoring_lock:
                batch = scoring["queue"][:SCORE_BATCH]
                del scoring["queue"][:SCORE_BATCH]
                if not batch:
                    scoring["running"] = False
                    return
            try:
                found = score_symbols(batch, provider)
            except Exception:  # noqa: BLE001 - one bad batch must not stop the rest
                log.exception("screener scoring failed for %s", batch)
                found = {}
            now = time.time()
            with scoring_lock:
                for symbol in batch:
                    if symbol in found:
                        scoring["done"][symbol] = (now, found[symbol])
                    scoring["busy"].discard(symbol)

    @app.post("/api/screener/scores")
    def screener_scores(body: dict = Body(...)) -> Response:
        raw = body.get("symbols") if isinstance(body, dict) else None
        if not isinstance(raw, list) or len(raw) > 200:
            return _error("bad_request", "Send up to 200 symbols.", 422)
        symbols = [s for s in dict.fromkeys(str(x).strip().upper() for x in raw) if SYMBOL_RE.match(s)]
        cache = getattr(provider, "cache", None)
        scores: dict[str, Any] = {}
        wanted: list[str] = []
        with scoring_lock:
            now = time.time()
            for symbol in symbols:
                hit = scoring["done"].get(symbol)
                if hit and now - hit[0] < SCORE_TTL:
                    scores[symbol] = hit[1].model_dump()
                    continue
                stored = cached_score(cache, symbol)
                if stored is not None:
                    scoring["done"][symbol] = (now, stored)
                    scores[symbol] = stored.model_dump()
                elif symbol not in scoring["busy"]:
                    wanted.append(symbol)
            if wanted:                               # the newest request goes first
                scoring["queue"] = wanted + [s for s in scoring["queue"] if s not in wanted]
                scoring["busy"].update(wanted)
            start = bool(scoring["queue"]) and not scoring["running"]
            if start:
                scoring["running"] = True
        if start:
            threading.Thread(target=scoring_worker, name="screener-scores", daemon=True).start()
        return JSONResponse({"scores": scores, "pending": len(symbols) - len(scores)},
                            headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------------------------------ watchlists
    def lists_body() -> Response:
        return JSONResponse([item.model_dump() for item in watch.lists()])

    def guarded(action: Callable[[], Any]) -> Response:
        try:
            action()
        except ValueError as exc:
            return _error("bad_request", str(exc), 422)
        return lists_body()

    @app.get("/api/lists")
    def lists_get() -> Response:
        return lists_body()

    @app.post("/api/lists")
    def lists_create(body: dict = Body(...)) -> Response:
        return guarded(lambda: watch.create(str(body.get("name") or "")))

    @app.delete("/api/lists/{name}")
    def lists_delete(name: str) -> Response:
        return guarded(lambda: watch.delete(name))

    @app.post("/api/lists/{name}/symbols")
    def lists_add(name: str, body: dict = Body(...)) -> Response:
        return guarded(lambda: watch.add(name, str(body.get("symbol") or "")))

    @app.delete("/api/lists/{name}/symbols/{symbol}")
    def lists_remove(name: str, symbol: str) -> Response:
        return guarded(lambda: watch.remove(name, symbol))

    @app.get("/api/lists/{name}/view")
    def lists_view(name: str) -> Response:
        found = watch.get(name)
        if found is None:
            return _error("not_found", f"There is no list called {name!r}.", 404)
        try:
            view = build_view(found, provider)
        except Exception as exc:  # noqa: BLE001
            log.exception("watchlist view failed")
            return _error("internal", f"The list could not be loaded ({type(exc).__name__}).", 500)
        return Response(content=view.model_dump_json(), media_type="application/json", headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------------------------------ portfolio
    def portfolio_body(data: Any) -> Response:
        return Response(content=data.model_dump_json(), media_type="application/json", headers={"Cache-Control": "no-store"})

    @app.get("/api/portfolio")
    def portfolio_get() -> Response:
        try:
            view = build_portfolio(portfolio.load(), provider)
        except Exception as exc:  # noqa: BLE001
            log.exception("portfolio view failed")
            return _error("internal", f"The portfolio could not be built ({type(exc).__name__}: {exc}).", 500)
        return portfolio_body(view)

    @app.post("/api/portfolio/trades")
    def portfolio_add(body: dict = Body(...)) -> Response:
        symbol = str(body.get("symbol") or "").strip().upper()
        lookup = getattr(provider, "try_info", None)
        try:
            if symbol and lookup is not None and not lookup(symbol):
                raise ValueError(f"Yahoo Finance has no quote for {symbol}. Check the ticker "
                                 "(Canadian listings end in .TO, e.g. RY.TO).")
            data = portfolio.add(symbol, str(body.get("side") or "buy"), body.get("shares"), body.get("price"),
                                 body.get("date"), str(body.get("note") or ""))
        except ValueError as exc:
            return _error("bad_request", str(exc), 422)
        return portfolio_body(data)

    @app.delete("/api/portfolio/trades/{trade_id}")
    def portfolio_delete(trade_id: str) -> Response:
        try:
            data = portfolio.delete(trade_id)
        except ValueError as exc:
            return _error("bad_request", str(exc), 422)
        return portfolio_body(data)

    @app.post("/api/portfolio/base")
    def portfolio_base(body: dict = Body(...)) -> Response:
        try:
            data = portfolio.set_base(str(body.get("base") or ""))
        except ValueError as exc:
            return _error("bad_request", str(exc), 422)
        return portfolio_body(data)

    @app.get("/api/quote")
    def quote_get(symbol: str = Query(..., min_length=1, max_length=20)) -> Response:
        try:
            found = quote(symbol.strip().upper(), provider)
        except Exception:  # noqa: BLE001
            return _error("not_found", f"Yahoo Finance has no quote for {symbol.strip().upper()}.", 404)
        return Response(content=found.model_dump_json(), media_type="application/json", headers={"Cache-Control": "no-store"})

    @app.get("/api/scan")
    def scan(q: str = Query(..., min_length=1, max_length=80), force_technicals: bool = False,
             account_size: float = 100_000.0, risk_pct: float = 0.01,
             with_: str = Query("", alias="with", max_length=400)) -> Response:
        status, body = execute(q, _settings(force_technicals, account_size, risk_pct), compare=_compare_list(with_))
        return Response(content=body, status_code=status, media_type="application/json")

    @app.get("/api/report.pdf")
    def report_pdf(q: str = Query(..., min_length=1, max_length=80), force_technicals: bool = False,
                   account_size: float = 100_000.0, risk_pct: float = 0.01) -> Response:
        """The plain-English report for the searched company as a PDF download."""
        status, body = execute(q, _settings(force_technicals, account_size, risk_pct))
        if status != 200:
            return Response(content=body, status_code=status, media_type="application/json")
        if body.startswith('{"kind":"etf"'):
            error = ScanError(code="not_equity", query=q, message="PDF reports are available for companies; the fund "
                              "check is shown on screen only.")
            return Response(content=error.model_dump_json(), status_code=422, media_type="application/json")
        try:
            from nrscanner.report import render_pdf
            result = ScanResult.model_validate_json(body)
            pdf = render_pdf(result)
        except Exception as exc:  # noqa: BLE001
            log.exception("PDF report failed for %r", q)
            error = ScanError(code="internal", query=q, message=f"The report could not be created ({type(exc).__name__}).")
            return Response(content=error.model_dump_json(), status_code=500, media_type="application/json")
        symbol = re.sub(r"[^A-Za-z0-9._-]", "_", result.resolution.symbol)
        filename = f"{symbol}-stock-report-{result.as_of:%Y-%m-%d}.pdf"
        return Response(content=pdf, media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"})

    @app.get("/api/scan/stream")
    def scan_stream(q: str = Query(..., min_length=1, max_length=80), force_technicals: bool = False,
                    account_size: float = 100_000.0, risk_pct: float = 0.01,
                    with_: str = Query("", alias="with", max_length=400)) -> StreamingResponse:
        settings = _settings(force_technicals, account_size, risk_pct)
        compare = _compare_list(with_)
        events: "queue.Queue[tuple[str, str]]" = queue.Queue()
        highest = [0.0]

        def progress(stage: str, label: str, pct: float) -> None:
            highest[0] = max(highest[0], min(max(float(pct), 0.0), 100.0))     # never goes backwards
            events.put(("progress", json.dumps({"stage": stage, "label": label, "pct": round(highest[0], 1)})))

        def worker() -> None:
            status, body = execute(q, settings, progress, compare)
            events.put(("result" if status == 200 else "error", body))
            events.put(("__end__", ""))

        threading.Thread(target=worker, name="scan-stream", daemon=True).start()

        def stream() -> Iterator[str]:
            yield _sse("progress", json.dumps({"stage": "resolve", "label": f"Resolving {q.strip()}…", "pct": 1}))
            while True:
                try:
                    event, data = events.get(timeout=15.0)
                except queue.Empty:
                    yield ": keep-alive\n\n"                                     # comment frame
                    continue
                if event == "__end__":
                    return
                yield _sse(event, data)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/api/yahoo-check")
    def yahoo_check(fresh: bool = False) -> Response:
        """What Yahoo Finance allows from the computer this runs on, in plain words."""
        from nrscanner.data import yahoocheck
        body = json.dumps(yahoocheck.run(fresh=fresh), indent=2, ensure_ascii=False)
        return Response(content=body, media_type="application/json", headers={"Cache-Control": "no-store"})

    @app.get("/api/backup")
    def backup_status() -> Response:
        body = backup.status() if backup is not None else {"enabled": False}
        return JSONResponse(body, headers={"Cache-Control": "no-store"})

    if access_code:
        from nrscanner import access
        access.install(app, access_code)            # before the static mount, so /login is matched first
    if STATIC_DIR.exists():
        app.mount("/", _NoCacheStatic(directory=STATIC_DIR, html=True), name="static")
    return app
