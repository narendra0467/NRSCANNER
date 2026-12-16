"""Command line entry point.

    nrscan                      start the dashboard and open it in the browser (same as `nrscan serve --open`)
    nrscan serve [--port 8000] [--host 127.0.0.1] [--open]
                                (--host 0.0.0.0 opens it to other devices, behind a passcode; PORT sets the port)
    nrscan passcode [--new]     show (or replace) the passcode other devices need
    nrscan open [--restart]     start the scanner in the background if needed and open it (what the shortcut runs)
    nrscan stop                 stop the scanner running in the background
    nrscan shortcut             put a shortcut that opens the scanner on the desktop
    nrscan track                         the scanner's own track record: past calls, graded
    nrscan scan AMD [--account-size 100000] [--risk-pct 1] [--json]
    nrscan cache clear
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import webbrowser
from typing import Optional, Sequence

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from nrscanner import __version__, fmt
from nrscanner.models import ScanResult, ScanSettings, StockAnalysis, TradePlan


def score_style(score: Optional[float], gate: float = 70.0) -> str:
    if score is None:
        return "dim"
    if score >= 80:
        return "bold green"
    if score > gate:
        return "green"
    if score >= 50:
        return "yellow"
    return "red"


def _tone_style(tone: Optional[str]) -> str:
    return {"positive": "green", "negative": "red"}.get(tone or "", "yellow")


# ------------------------------------------------------------------------------------------- render
def render_scan(result: ScanResult, console: Console) -> None:
    verdict = result.verdict
    target = result.target
    console.print()
    title = Text(f"{target.company.name} ({target.company.symbol})", style="bold")
    if result.resolution.note:
        title.append(f"   {result.resolution.note}", style="dim")
    console.print(title)

    body = Text(verdict.headline or "No verdict", style="bold")
    if verdict.narrative:
        body.append("\n\n" + verdict.narrative, style="none")
    if verdict.head_to_head:
        body.append("\n\n" + verdict.head_to_head, style="italic")
    console.print(Panel(body, title="Verdict", border_style="green" if verdict.winner else "yellow"))

    ranking = Table(title="Ranking", show_lines=False, header_style="bold")
    for column, justify in (("#", "right"), ("Symbol", "left"), ("Company", "left"), ("Price", "right"),
                            ("Fundamental", "right"), ("Grade", "center"), ("Valuation", "right"),
                            ("Technical", "right"), ("Risk", "right"), ("Rating", "left")):
        ranking.add_column(column, justify=justify)
    ordered = sorted(result.stocks, key=lambda s: (s.verdict.rank is None, s.verdict.rank or 0))
    for stock in ordered:
        f = stock.fundamental
        technical = fmt.score(stock.technical.score) if stock.technical else "gated"
        ranking.add_row(
            str(stock.verdict.rank or "-"),
            Text(stock.company.symbol + (" *" if stock.company.is_target else ""), style="bold"),
            stock.company.name[:34],
            fmt.price(stock.company.price, stock.company.currency),
            Text(f"{f.score:.1f}", style=score_style(f.score, f.gate_threshold)),
            f.grade,
            fmt.score(stock.valuation.score),
            technical,
            f"{fmt.score(stock.risk.risk_score)} {stock.risk.label}",
            Text(stock.verdict.rating_label, style=_tone_style(stock.verdict.tone)),
        )
    console.print(ranking)
    console.print(Text("* the ticker you searched", style="dim"))

    for stock in ordered:
        render_stock(stock, console)

    if result.market.summary:
        console.print(Panel(result.market.summary, title=f"Market: {result.market.regime_label}",
                            border_style=_tone_style(result.market.tone)))
    for warning in result.warnings:
        console.print(Text(f"! {warning}", style="yellow"))
    console.print(Text(result.disclaimer, style="dim"))


def render_stock(stock: StockAnalysis, console: Console) -> None:
    company, f = stock.company, stock.fundamental
    header = Text()
    header.append(f"{company.symbol}  ", style="bold")
    header.append(f"{f.score:.1f}/100 ({f.grade})", style=score_style(f.score, f.gate_threshold))
    header.append(f"   {f.template_label} template   confidence {f.confidence:.0f}%   ")
    header.append("GATE PASSED" if f.passed_gate else f"GATE NOT PASSED (needs > {f.gate_threshold:.0f})",
                  style="green" if f.passed_gate else "red")
    console.print()
    console.rule(header)
    if company.peer_reason:
        console.print(Text(f"Competitor because: {company.peer_reason}", style="dim"))

    pillars = Table(show_header=True, header_style="bold", box=None, padding=(0, 2))
    for column, justify in (("Pillar", "left"), ("Score", "right"), ("Weight", "right"), ("Coverage", "right"),
                            ("What drove it", "left")):
        pillars.add_column(column, justify=justify)
    for pillar in f.pillars:
        pillars.add_row(pillar.name,
                        Text(fmt.score(pillar.score) if pillar.sufficient else "n/a", style=score_style(pillar.score)),
                        f"{pillar.weight:.0f}%", fmt.pct(pillar.coverage, 0), pillar.summary or "")
    console.print(pillars)

    for flag in f.flags:
        style = {"critical": "bold red", "warning": "yellow"}.get(flag.severity, "dim")
        effect = []
        if flag.penalty:
            effect.append(f"-{flag.penalty:g} pts")
        if flag.cap is not None:
            effect.append(f"cap {flag.cap:g}")
        suffix = f"  [{', '.join(effect)}]" if effect else ""
        console.print(Text(f"  {flag.severity.upper()}: {flag.title} — {flag.message}{suffix}", style=style))

    fair = stock.valuation.fair_value
    if fair and fair.base is not None:
        console.print(Text.assemble(
            "  Fair value ", (fmt.price(fair.base, fair.currency), "bold"),
            f" (bear {fmt.price(fair.bear, fair.currency)} / bull {fmt.price(fair.bull, fair.currency)})"
            f" vs price {fmt.price(fair.price, fair.currency)}  →  upside ",
            (fmt.pct(fair.upside_pct, signed=True), "green" if (fair.upside_pct or 0) > 0 else "red"),
            f"   [{stock.valuation.label}]"))

    if stock.technical and stock.technical.plan:
        render_plan(stock.technical.plan, stock, console)
    elif stock.technical_note:
        console.print(Text(f"  {stock.technical_note}", style="dim"))
    if stock.trust is not None:
        render_trust(stock, console)
    if stock.verdict.headline:
        console.print(Text(f"  → {stock.verdict.headline}", style=_tone_style(stock.verdict.tone)))


def render_trust(stock: StockAnalysis, console: Console) -> None:
    trust = stock.trust
    style = {"high": "green", "medium": "yellow", "low": "red", "blocked": "bold red"}.get(trust.level, "yellow")
    lines = Text()
    lines.append(trust.headline, style="bold")
    for point in trust.points:
        lines.append(f"\n{point.question} ", style="bold")
        lines.append(point.answer, style=_tone_style(point.tone))
        lines.append(f"\n  {point.text}", style="dim")
    for check in trust.checks:
        if check.status in ("warn", "fail"):
            lines.append(f"\n{'✗' if check.status == 'fail' else '!'} {check.title}: {check.detail}",
                         style="red" if check.status == "fail" else "yellow")
    if trust.history and trust.history.text:
        lines.append(f"\n{trust.history.text}", style="cyan")
    console.print(Panel(lines, title=f"How reliable is this? {trust.label}  ({trust.checks_passed}/{trust.checks_run} checks passed)",
                        border_style=style))


def render_track_record(record, console: Console) -> None:
    console.print()
    console.print(Panel(Text(record.headline, style="bold"), title="Track record", border_style="cyan"))
    for group in record.groups:
        console.print(Text(f"  {group.text}"))
    if record.recent:
        table = Table(show_lines=False, header_style="bold")
        for column, justify in (("Date", "left"), ("Symbol", "left"), ("Score", "right"), ("Answer", "left"),
                                ("Price then", "right"), ("Now", "right"), ("Share", "right"), ("Market", "right"),
                                ("Days", "right"), ("Plan", "left")):
            table.add_column(column, justify=justify)
        for call in record.recent:
            table.add_row(call.date, call.symbol, fmt.score(call.score), call.answer[:38],
                          fmt.price(call.price, call.currency), fmt.price(call.price_now, call.currency),
                          fmt.pct(call.stock_return, 1, signed=True), fmt.pct(call.market_return, 1, signed=True),
                          str(call.days if call.days is not None else "-") + ("" if call.graded else " (too new)"),
                          call.plan or "")
        console.print(table)
    for note in record.notes:
        console.print(Text(f"  {note}", style="dim"))


def render_plan(plan: TradePlan, stock: StockAnalysis, console: Console) -> None:
    ccy = plan.currency
    technical = stock.technical
    lines = Text()
    lines.append(f"{plan.action_label}", style="bold")
    lines.append(f"   setup: {plan.setup_label}")
    if technical is not None:
        lines.append(f"   technical score {fmt.score(technical.score)} ({technical.regime_label})")
    if plan.has_entry:
        lines.append("\nEntry ")
        lines.append(fmt.price(plan.entry, ccy), style="bold cyan")
        if plan.entry_zone_low is not None and plan.entry_zone_high is not None:
            lines.append(f"  (buy zone {fmt.price(plan.entry_zone_low, ccy)} – {fmt.price(plan.entry_zone_high, ccy)})")
        lines.append("\nStop  ")
        lines.append(fmt.price(plan.stop, ccy), style="bold red")
        lines.append(f"  ({fmt.pct(plan.stop_pct)} risk per share)")
        for target in plan.targets:
            lines.append(f"\n{target.label}   ")
            lines.append(fmt.price(target.price, ccy), style="bold green")
            lines.append(f"  ({fmt.pct(target.gain_pct, signed=True)}, {fmt.number(target.reward_risk, 1)}R)  {target.basis}")
        if plan.position and plan.position.shares:
            p = plan.position
            lines.append(f"\nSize  {p.shares:,} shares ≈ {fmt.money(p.position_value, ccy)} "
                         f"({fmt.pct(p.position_pct)} of account), risking {fmt.money(p.risk_amount, ccy)}")
    else:
        for trigger in plan.triggers:
            lines.append(f"\nWait for: {trigger}")
        ladder = plan.ladder
        if ladder is not None and ladder.buy and ladder.stop:
            lines.append("\n" + ("Prices once the wait is over" if ladder.status == "pending" else "Prices to watch (not a buy signal)"),
                         style="bold")
            if ladder.note:
                lines.append(f"\n{ladder.note}", style="dim")
            lines.append(f"\nBuy   {fmt.price(ladder.buy, ccy)}  (zone {fmt.price(ladder.buy_low, ccy)} – {fmt.price(ladder.buy_high, ccy)})")
            lines.append(f"\nStop  {fmt.price(ladder.stop, ccy)}  ({fmt.pct(ladder.stop_pct)} below the buy price)")
            for target in ladder.targets:
                lines.append(f"\n{target.label}   {fmt.price(target.price, ccy)}  ({fmt.pct(target.gain_pct, signed=True)})")
    for warning in plan.warnings:
        lines.append(f"\n! {warning}", style="yellow")
    console.print(Panel(lines, title="Trade plan", border_style="cyan" if plan.has_entry else "yellow"))


# --------------------------------------------------------------------------------------------- main
def _serve(host: str, port: int, open_browser: bool) -> int:
    import uvicorn

    from nrscanner import access, cloudsync
    from nrscanner.api import create_app

    hosted = bool(os.environ.get("NRSCANNER_PASSCODE", "").strip())      # set on a cloud host
    passcode = os.environ.get("NRSCANNER_PASSCODE", "").strip() or (
        None if host in access.LOOPBACK else access.load_passcode())
    backup = cloudsync.from_env()
    if backup is not None:
        restored = backup.restore()
        print(f"Backup: {backup.repo} ({backup.branch}) — restored {', '.join(restored) or 'nothing yet'}"
              + (f"; {backup.last_error}" if backup.last_error else ""))
    app = create_app(access_code=passcode, backup=backup, on_shutdown=backup.flush if backup is not None else None)
    if backup is not None:
        backup.start()

    url = f"http://{'localhost' if host in ('127.0.0.1', '0.0.0.0') else host}:{port}"
    print(f"NR Stock Scanner {__version__} — dashboard at {url}  (Ctrl+C to stop)")
    if passcode and not hosted:
        print(f"Other devices on your network: http://{_lan_address()}:{port}  — passcode {passcode}")
    if open_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    extra = {"proxy_headers": True, "forwarded_allow_ips": "*"} if hosted else {}
    if hosted:                               # a cloud host: say in its log what Yahoo allows from there
        from nrscanner.data import yahoocheck
        yahoocheck.report_to_log_soon()
    uvicorn.run(app, host=host, port=port, log_level="warning", **extra)
    return 0


def _lan_address() -> str:
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))           # no packet is sent: this only picks the outgoing interface
            return probe.getsockname()[0]
    except OSError:
        return "this-computer"


_CHECK_MARKS = {"pass": ("✓", "green"), "warn": ("!", "yellow"), "fail": ("✕", "red"), "info": ("i", "dim")}


def render_etf(report, console: Console) -> None:
    """An ETF check in the terminal: answer, checks, holdings, returns, timing."""
    tone = _tone_style(report.answer_tone)
    console.print(Panel(Text.assemble((report.answer + "\n", f"bold {tone}"), report.answer_reason),
                        title=f"{report.name} ({report.symbol}) · {report.fund_type_label}", border_style=tone))
    for check in report.checks:
        mark, style = _CHECK_MARKS.get(check.status, ("•", "dim"))
        console.print(Text.assemble((f" {mark} ", f"bold {style}"), (check.question + " ", "bold"), check.answer))
        if check.detail:
            console.print(Text(f"     {check.detail}", style="dim"))
    holdings = report.look_through or report.holdings
    if report.holdings_note:
        console.print(Text(report.holdings_note, style="italic"))
    if holdings:
        table = Table(title="Largest holdings" + (f" (inside {report.look_through_of})" if report.look_through else ""))
        for column in ("Symbol", "Name", "Weight"):
            table.add_column(column)
        for row in holdings[:10]:
            table.add_row(row.symbol or "—", row.name, fmt.pct(row.weight, 1))
        console.print(table)
    if report.returns:
        console.print("Returns: " + " · ".join(f"{r.label} {fmt.pct(r.value, 1, signed=True)}" for r in report.returns))
    if report.worst_drop_text:
        console.print(report.worst_drop_text)
    if report.timing:
        console.print(Panel(report.timing, title="Is now a good time?"))
    console.print(f"Yahoo Finance: {report.yahoo_url}  ·  holdings: {report.holdings_url}")
    console.print(Text(report.disclaimer, style="dim"))


def render_mood(mood, console: Console) -> None:
    tone = _tone_style(mood.tone)
    console.print(Panel(Text.assemble((f"{mood.label} — {mood.score:.0f} / 100\n" if mood.score is not None else "", f"bold {tone}"),
                                      mood.headline + "\n\n" + mood.meaning), title="Market mood (US)", border_style=tone))
    for component in mood.components:
        score = "—" if component.score is None else f"{component.score:3.0f}"
        console.print(Text.assemble((f" {score} ", "bold"), (f"{component.name:<26}", "bold"), f"{component.label:<14} ",
                                    (component.reading, "dim")))
    if mood.compare:
        console.print(" · ".join(f"{c.label}: {c.score:.0f} ({c.mood})" for c in mood.compare if c.score is not None))
    if mood.vix_text:
        console.print(mood.vix_text)
    for note in mood.notes:
        console.print(Text(note, style="dim"))


def render_timing(report, console: Console) -> None:
    tone = _tone_style(report.tone)
    console.print(Panel(report.summary + (f"\n\n{report.method_test}" if report.method_test else ""),
                        title=f"Timing — {report.symbol}", border_style=tone))
    cycle = report.cycle
    if cycle.available:
        console.print(Text.assemble(("Price cycle: ", "bold"), f"{cycle.phase_label} ({cycle.confidence_label.lower()}). ",
                                    cycle.text))
        console.print(Text(cycle.edge_text, style="dim"))
    else:
        console.print(Text(f"Price cycle: not measured — {cycle.reason}.", style="dim"))
    seasonal = report.seasonal
    console.print(Text.assemble(("Seasonal windows: ", "bold"), seasonal.headline if seasonal.available
                                else f"not tested — {seasonal.reason}."))
    for window in seasonal.windows:
        console.print(f"  • {window.status_text}. {window.text} ({window.strength_label.lower()})")


def render_ownership(report, console: Console) -> None:
    console.print(Panel(report.headline + ("\n" + report.text if report.text else ""), title="Who is buying",
                        border_style=_tone_style(report.tone)))
    for trade in [t for t in report.trades if t.kind in ("buy", "sell")][:8]:
        value = f"{trade.value:,.0f}" if trade.value else "—"
        console.print(Text(f"  {trade.date}  {trade.kind_label:<22} {trade.insider:<28} {value:>14}", style="dim"))
    if report.holders_text:
        console.print(report.holders_text)


def render_market_scan(scan, console: Console) -> None:
    console.print(Panel(f"{scan.analysed:,} companies: {scan.universe_text}.", title=f"Market timing scan — {scan.month_label}"))
    console.print(Text("Price cycle", style="bold"))
    console.print(scan.cycle_headline)
    console.print(Text(scan.cycle_evidence_text, style=_tone_style("positive" if scan.cycle_verdict == "works" else "negative")))
    for pick in scan.cycle_picks[:15]:
        console.print(f"  {pick.symbol:<10} {pick.name[:34]:<34} {pick.phase_label:<11} {pick.confidence or '':<7} {pick.sector}")
    console.print(Text(f"Seasonal windows opening in {scan.next_month_label}", style="bold"))
    console.print(Text(scan.seasonal_evidence.text, style=_tone_style("positive" if scan.seasonal_evidence.verdict == "works" else "negative")))
    for pick in scan.seasonal_next[:15]:
        w = pick.window
        console.print(f"  {pick.symbol:<10} {pick.name[:34]:<34} {w.label:<11} rose {w.hits}/{w.years} yrs  {w.strength}")
    for note in scan.notes:
        console.print(Text(note, style="dim"))


def _scan(args: argparse.Namespace) -> int:
    from nrscanner import engine
    from nrscanner.data import DiskCache, YahooProvider
    from nrscanner.errors import ScanFailure
    from nrscanner.trust import Ledger

    console = Console()
    settings = ScanSettings(force_technicals=args.force_technicals, account_size=args.account_size,
                            risk_pct=args.risk_pct / 100.0)
    provider = YahooProvider(DiskCache(), refresh=args.refresh)

    def progress(stage: str, label: str, pct: float) -> None:
        if not args.json:
            console.print(Text(f"  [{pct:3.0f}%] {label}", style="dim"))

    try:
        result = engine.run_scan(args.ticker, settings=settings, provider=provider, progress=progress,
                                 ledger=None if args.no_record else Ledger())
    except ScanFailure as failure:
        if failure.fund_symbol:
            from nrscanner.etf import analyze_etf
            try:
                report = analyze_etf(failure.fund_symbol, provider, query=args.ticker, progress=progress)
            except ScanFailure as fund_failure:
                failure = fund_failure
            else:
                if args.json:
                    print(report.model_dump_json(indent=2))
                else:
                    render_etf(report, console)
                return 0
        if args.json:
            print(failure.to_model().model_dump_json(indent=2))
        else:
            console.print(Text(f"{failure.message}", style="bold red"))
            for suggestion in failure.suggestions:
                console.print(f"  try: {suggestion.symbol}  {suggestion.name or ''}  {suggestion.note or ''}")
        return 2
    if args.json:
        print(result.model_dump_json(indent=2))
    else:
        render_scan(result, console)
        if result.ownership:
            render_ownership(result.ownership, console)
        if result.timing:
            render_timing(result.timing, console)
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="nrscan", description="Senior-fund-manager stock scanner (US + Canada).")
    parser.add_argument("--version", action="version", version=f"nrscan {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true", help="log data-layer activity")
    sub = parser.add_subparsers(dest="command")

    serve = sub.add_parser("serve", help="start the browser dashboard")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=int(os.environ.get("PORT") or 8000))
    serve.add_argument("--open", action="store_true", help="open the dashboard in the default browser")

    scan = sub.add_parser("scan", help="scan one ticker in the terminal")
    scan.add_argument("ticker")
    scan.add_argument("--force-technicals", action="store_true",
                      help="no longer needed: the chart prices are now worked out for every stock")
    scan.add_argument("--account-size", type=float, default=100_000.0)
    scan.add_argument("--risk-pct", type=float, default=1.0, help="percent of the account risked per trade")
    scan.add_argument("--refresh", action="store_true", help="ignore cached Yahoo data")
    scan.add_argument("--json", action="store_true", help="print the raw ScanResult JSON")
    scan.add_argument("--no-record", action="store_true", help="do not write this scan into the track record")

    timing = sub.add_parser("timing", help="price cycle and seasonal windows of one ticker")
    timing.add_argument("ticker")
    market = sub.add_parser("market-scan", help="scan every large US and Canadian company for cycle and season")
    market.add_argument("--json", action="store_true", help="print the raw TimingScan JSON")
    sub.add_parser("track", help="show the scanner's own track record: past calls, graded")
    sub.add_parser("mood", help="show the market mood (fear & greed meter) for the US stock market")

    code = sub.add_parser("passcode", help="show the passcode other devices need (with --new, replace it)")
    code.add_argument("--new", action="store_true", help="make a new passcode; every device must enter it again")

    opener = sub.add_parser("open", help="start the scanner in the background if needed, then open it in the browser")
    opener.add_argument("--port", type=int, default=8000)
    opener.add_argument("--no-browser", action="store_true", help="start it, but do not open the browser")
    opener.add_argument("--restart", action="store_true", help="stop the running scanner first (after an update)")
    stopper = sub.add_parser("stop", help="stop the scanner running in the background on this computer")
    stopper.add_argument("--port", type=int, default=8000)
    sub.add_parser("shortcut", help="put a shortcut that opens the scanner on the desktop (run it in each new clone)")

    cache = sub.add_parser("cache", help="manage the on-disk data cache")
    cache.add_argument("action", choices=["clear", "path"])

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")

    if args.command is None:
        return _serve("127.0.0.1", 8000, open_browser=True)
    if args.command == "serve":
        return _serve(args.host, args.port, args.open)
    if args.command == "open":
        from nrscanner import desktop
        return desktop.open_scanner(port=args.port, browser=not args.no_browser, restart=args.restart)
    if args.command == "stop":
        from nrscanner import desktop
        return desktop.stop_scanner(port=args.port)
    if args.command == "shortcut":
        from nrscanner import desktop
        try:
            made = desktop.make_shortcut()
        except desktop.ShortcutError as exc:
            print(f"No shortcut was made: {exc}", file=sys.stderr)
            return 1
        print(desktop.describe(made))
        return 0
    if args.command == "passcode":
        from nrscanner.access import load_passcode, passcode_path
        if os.environ.get("NRSCANNER_PASSCODE"):
            print("This copy uses the NRSCANNER_PASSCODE setting of its host; change it there.")
            return 0
        print(f"Passcode: {load_passcode(new=args.new)}   (kept in {passcode_path()})")
        return 0
    if args.command == "scan":
        return _scan(args)
    if args.command == "track":
        from nrscanner.data import DiskCache, YahooProvider
        from nrscanner.trust import Ledger, review
        render_track_record(review(Ledger(), YahooProvider(DiskCache()).bars), Console())
        return 0
    if args.command == "timing":
        from nrscanner.data import DiskCache, YahooProvider
        from nrscanner.timing import load_timing
        provider = YahooProvider(DiskCache())
        symbol = args.ticker.strip().upper()
        info = provider.try_info(symbol) or {}
        render_timing(load_timing(symbol, provider, currency=info.get("currency") or "USD"), Console())
        return 0
    if args.command == "market-scan":
        from nrscanner.data import DiskCache, YahooProvider
        from nrscanner.timing.scan import run_timing_scan
        console = Console()
        scan_result = run_timing_scan(YahooProvider(DiskCache()), progress=None if args.json else
                                      (lambda label, pct: console.print(Text(f"  [{pct:3.0f}%] {label}", style="dim"))))
        if args.json:
            print(scan_result.model_dump_json(indent=2))
        else:
            render_market_scan(scan_result, console)
        return 0
    if args.command == "mood":
        from nrscanner.data import DiskCache, YahooProvider
        from nrscanner.market_mood import load_mood
        render_mood(load_mood(YahooProvider(DiskCache())), Console())
        return 0
    if args.command == "cache":
        from nrscanner.data import DiskCache
        store = DiskCache()
        if args.action == "path":
            print(store.directory)
        else:
            print(f"removed {store.clear()} cached datasets from {store.directory}")
        return 0
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
