# NR Stock Scanner — the Narendra Reddy Scanner

Type a US or Canadian ticker. The scanner scores the business out of 100 the way a fund manager would,
shows an **entry price** with its stop-loss and first target for every stock, recommends buying **only if
it scores above 70** and the chart offers an entry, runs the same analysis on its three closest
competitors, and tells you which of the four is the one to own.

Every report also says **how far it can be relied on**: the figures are compared with the company's
official filings, the score is shown as a range rather than a single number, and every call is written
into a track record that grades itself against what the share price did next.

## Open the scanner — and put it on your desktop

> **Asking an AI agent to do it?** Say: *"Read README.md in this folder and open the scanner."*
> The steps below are written so that an agent can follow them exactly, on macOS, Windows or Linux, from
> wherever the repository was cloned.

### First time on a computer

You need an internet connection. Nothing needs administrator rights.

**0. Get the code** (skip this if you already have the folder):

```bash
git clone https://github.com/narendra0467/NRSCANNER.git NRSTOCKSCANNER
cd NRSTOCKSCANNER
```

The scanner's code is on the `main` branch of `github.com/narendra0467/NRSCANNER`. (It used to live on the
`nrscanner` branch of `narendra0467/stock_scanner`, whose `main` is an older, different project.)

Run every command below **inside that folder**: the one that holds `pyproject.toml` and `src/nrscanner`.

**1. Make sure `uv` is installed.** It installs the right Python and the scanner's packages. Check with
`uv --version`. If that fails, install it, then open a new terminal and come back to the folder:

| System | Install uv |
|---|---|
| macOS, Linux | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| Windows (PowerShell) | `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 \| iex"` |

On macOS and Linux it lands in `~/.local/bin/uv`; use that full path if a new terminal still cannot find it.

**2. Install the scanner:**

```bash
uv sync
```

This downloads Python 3.12 and the packages the first time (about a minute), into a `.venv` folder inside
the repository.

**3. Put the shortcut on the desktop:**

```bash
uv run nrscan shortcut
```

It prints `Made:` and where the shortcut went. The shortcut points at **this** folder, wherever it is.

**4. Open the scanner:**

```bash
uv run nrscan open
```

This starts the scanner in the background and opens <http://localhost:8000> in the browser. It is done when
the browser shows the scanner's search box. (An agent can check with
`curl -s http://127.0.0.1:8000/api/health`, which answers `{"status":"ok",...}`.)

### Giving it to a friend

The repository is public. A friend clones it on their own computer and follows the same steps, or asks their
AI agent to: *"Clone https://github.com/narendra0467/NRSCANNER, read its README.md and open the scanner."*
Each computer keeps its own data (portfolio, watchlists, track record) in its own `~/.nrscanner` folder;
nothing is shared between you.

### Every day after that

Double-click **NR Stock Scanner** on the desktop, or search for it (Cmd+Space on a Mac, the Start menu on
Windows, the app launcher on Linux). If the scanner is not running, the shortcut starts it and opens the page
a few seconds later. If it is already running, the page opens at once. The scanner keeps running quietly
after you close the browser, until you stop it or restart the computer.

Then search `AMD`, `SHOP.TO`, `RY`, `BRK.B`, `TSX:SHOP`, or a company name such as `royal bank`.
A first scan takes 5–15 seconds (about 100 requests to Yahoo Finance); repeats are instant for 15 minutes.

### What the shortcut is

| System | What `nrscan shortcut` makes | Found by |
|---|---|---|
| macOS | `~/Applications/NR Stock Scanner.app`, plus a link to it on the Desktop | Spotlight ("NR Stock"), Launchpad |
| Windows | `NR Stock Scanner` on the Desktop and in the Start menu | Start menu search |
| Linux | `~/.local/share/applications/nr-stock-scanner.desktop`, plus a copy on the Desktop | the app launcher |

Each one runs `nrscan open` from the folder it was made in. On macOS and Linux it runs it through `uv`, which
also installs any new packages after the code is updated. On Windows it runs the project's own Python without
a console window. Running `nrscan shortcut` again replaces the old shortcut. On a Mac it refuses to replace an
app of the same name that is not this scanner's.

macOS is tested on a real computer. The Windows and Linux shortcuts follow the same plan and are covered by
tests, but have not yet been tried on a real Windows or Linux computer.

### Commands

| Command | What it does |
|---|---|
| `uv run nrscan open` | Start the scanner in the background if it is not running, then open it in the browser. |
| `uv run nrscan open --restart` | Stop the running scanner and start it again: use this after updating the code. |
| `uv run nrscan stop` | Stop the scanner. |
| `uv run nrscan shortcut` | Make (or remake) the desktop shortcut for this folder. |
| `uv run nrscan` | Run the scanner in this terminal instead; Ctrl+C stops it. |

### Updating, moving and fixing

- **After `git pull`:** run `uv sync`, then `uv run nrscan open --restart`. A scanner that is already running
  keeps the old code until it is restarted.
- **Moved the folder, or cloned it somewhere else:** run `uv sync` and `uv run nrscan shortcut` in the new
  folder. The shortcut then points there.
- **"Another program is using port 8000":** something else holds the scanner's address. Quit it, or run
  `uv run nrscan stop` if it is an older copy of the scanner, then try again.
- **"The scanner did not start":** what it printed is in `server.log` in the data folder (below).
- **The shortcut says the folder was moved or deleted:** see "Moved the folder" above.
- **Your data stays outside the repository**, in `~/.nrscanner` (Windows: `C:\Users\<you>\.nrscanner`): the
  portfolio, watchlists, track record and `server.log`. Deleting or cloning the repository again keeps them.
  Set `NRSCANNER_HOME` to use another folder.

### Notes for an AI agent

- Work in the repository root, on the `main` branch of NRSCANNER. Use the commands above as written; do not use
  `sudo`.
- If `uv run nrscan shortcut` says an existing app "is not this scanner's shortcut", do not delete it: ask the
  person what to do.
- Do not start the scanner with `--host 0.0.0.0` or put it on the internet unless the person asks; it is
  meant to run on this computer only.
- Scans you run yourself to test something are written into the person's track record. Use
  `NRSCANNER_HOME=<a scratch folder>` for test runs, or `nrscan scan TICKER --no-record`.

## What you see

You first see the **simple report**, written for someone new to investing: a one-line answer (buy / wait /
no), the **entry price** right under it, the score, a seven-question report card in plain words, whether the
price looks fair, and the buy price, the safety exit and the profit targets as numbered steps.

- **Entry price** is shown for every stock, whatever its score or answer: the price to buy at, the
  stop-loss, the first target and, on a wait, the other way in (a close above a level, such as the 50-day
  average). It says plainly what the scanner itself thinks: "this is the plan", "the scanner says wait,
  so this is not an order today" (and why), or "below our pass mark, so this is information, not a buy".
  When there is no solid support below the price it gives the nearest support, or says there is none. A
  price below the bar never counts in the ranking and is never written into the track record as a call.

- **How reliable is this report?** sits right under the answer: four plain questions (are the numbers right,
  is the answer firm, do the professionals agree, has the scanner proved itself), with every check listed.
- **Track record** (top right) shows every past call and what happened to the share price afterwards.
- **Key prices** lists, as one table: the buy zone at support, the price to stop buying above, the stop-loss and
  three take-profit prices. On a live plan they are the order. When the answer is "wait" they are shown as
  *prices to watch*, with the rule that keeps them from being a trade (for example "the stop-loss would sit 14%
  below the buy price; we allow 12%"). They are drawn on the chart and included in the PDF.
- **Download report (PDF)** saves that report as a file (`AMD-stock-report-2026-11-16.pdf`).
- **Show full analysis** switches to the detailed view with every metric, model and chart behind the answer.
  The choice is remembered.

## Compare companies: which one should I choose?

**Compare** in the top bar puts two to five companies side by side, for example `TSM` and `NVDA`. Add them
there, or press **⇄ Add to comparison** on any company's report and then **Compare now**. A link such as
`http://localhost:8000/#/compare/TSM,NVDA` opens a comparison directly.

Each company gets the same full analysis as a report: the score out of 100, the price check, the chart and
its **entry price** (with stop-loss and first target), and the risk. Then:

- **Which one should I choose?** gives the scanner's answer: "Choose TSM over NVDA", "a close call", or
  "neither passes our quality bar" (and which is the stronger anyway). It says why in plain words, what to do
  about the pick today (its entry price, and whether the chart says buy or wait), what speaks against it,
  and what the answer cannot tell you.
- **Question by question**: the better business, the better price, faster growth, more profit, financial
  safety, cash quality, the chart right now, the lower risk and analysts' targets, with a ✓ for the company
  ahead on each and the numbers behind it.
- **Every number side by side**: the full comparison table.

The pick follows the same ranking as the reports (companies above the pass mark of 70 first, then the
overall score that weighs the business most), so a comparison never disagrees with a report. It is the
scanner's reading of the numbers, not a forecast. Funds are not compared; search them on their own.

## Use it from your phone or any laptop (free, on Render)

> **Does not work at the moment.** In December 2026 Yahoo Finance refused its data to Render's servers
> (`/api/yahoo-check` on the hosted copy showed the refusal), so scans and the screener fail there. Run the
> scanner on your own computer instead, as above. The steps below are kept for when that changes.

The scanner is a Python program that has to keep running to answer each search, so it needs a host that runs
Python. [Render](https://render.com)'s free plan does, and this repository is set up for it (`render.yaml`).
Netlify cannot run it: it serves ready-made pages and short JavaScript functions.

The code is on the `main` branch of `github.com/narendra0467/NRSCANNER`. Your saved data (portfolio,
watchlists, track record) must never go into the code repository, so it gets a private repository of its own.

1. **A private place for your saved data.** On github.com: **New repository** → name it `my-scanner-data` →
   **Private** → tick **Add a README file** → Create.
2. **A key to it.** GitHub → Settings → Developer settings → *Fine-grained tokens* → *Generate new token* →
   Repository access: *Only select repositories* → `my-scanner-data` → Permissions: **Contents: Read and write** →
   Generate. Copy it.
3. **Start it on Render.** Open
   <https://render.com/deploy?repo=https://github.com/narendra0467/NRSCANNER>, sign in with GitHub and let
   Render see the `NRSCANNER` repository. (Or in Render: **New → Blueprint** → that repository → branch
   `main`.) Render asks for three values:
   - `NRSCANNER_PASSCODE` — what you will type on your phone to open the scanner (8+ digits or characters);
   - `NRSCANNER_BACKUP_REPO` — `narendra0467/my-scanner-data`;
   - `NRSCANNER_BACKUP_TOKEN` — the token from step 2.
4. Open the `https://….onrender.com` address it gives you on any device and enter the passcode once.

Every `git push` to `main` redeploys it. Your saved data is copied every 30 seconds to the
private repository and restored when the server wakes, because the free server forgets everything when it
sleeps (after 15 minutes without visitors; the next visit takes about a minute). `GET /api/backup` shows when
it last saved, or why it did not: a public repository is refused. The online copy keeps its own data, separate
from the one on your computer.

To open the copy on your computer to other devices at home instead: `uv run nrscan serve --host 0.0.0.0`
(it prints the address and the passcode; `uv run nrscan passcode` shows it again).

Other commands:

```bash
uv run nrscan serve --port 8080      # dashboard on another port, without opening a browser
uv run nrscan scan AMD               # the same analysis in the terminal
uv run nrscan scan AMD --json        # raw result
uv run nrscan scan AMD --no-record   # scan without writing the call into the track record
uv run nrscan track                  # the track record: every past call, graded
uv run nrscan cache clear            # forget cached Yahoo data (~/.cache/nrscanner); the track record is kept
uv run pytest                        # offline tests on recorded data
```

The gear icon in the dashboard sets your account size and risk per trade (used for position sizing).

## What it does

1. **Resolves the ticker** — share classes (`BRK.B`), exchange prefixes (`TSX:SHOP`), names; refuses ETFs,
   funds, Canadian Depositary Receipts and preferred shares with a pointer to the right symbol.
2. **Fundamental score (0–100)** from seven weighted pillars: valuation, profitability & returns, growth,
   financial health, cash-flow & earnings quality, capital allocation, outlook & sentiment. Companies are
   scored on the template that fits them — general, bank, insurer, REIT, utility/pipeline, cyclical
   resources — and red flags (cash burn, distress, dilution, manipulation screens, thin data) subtract
   points or cap the score. Includes Piotroski F, Altman Z and Beneish M.
3. **Valuation** — multiples against absolute norms, the industry and the company's own history, plus
   intrinsic models (10-year DCF and reverse DCF, justified price-to-book for banks, dividend discount,
   FFO multiple for REITs, cross-checks) blended into a bear / base / bull fair-value range.
4. **The gate** — strictly above 70, decided in one place (`engine.py`).
5. **Technical plan** for every stock (below the gate it is information only): regime and setup, buy zone and ideal entry, stop below real
   structure, TP1–TP3 at real resistance, reward-to-risk, position size, what cancels the plan — or an
   explicit "wait" with the conditions that would trigger an entry.
6. **Competitors** — the three most relevant listed rivals (same industry, size, "also watched",
   business-description similarity; Canadian companies get Canadian peers first), analysed identically.
7. **Verdict** — a ranking and the pick. Only a company that clears the gate can be the pick; if none
   does, it says so.

## Quick swings through 2x funds

The **Swings** page is for short trades in strong US stocks through funds that move twice the stock each
day (NVDL for NVDA, TSLL for TSLA ...). It reads top to bottom as one plan:

1. **The plan in three steps** — pick a strong stock that has a 2x fund; buy the fund at the next open after
   the stock has fallen for two or three days, with no more than a tenth of your swing money; sell at the
   open after the stock first closes back above its 5-day average, or after 10 trading days, or at once if
   the fund is 20% below what you paid.
2. **What to do at the next open** — one line ("Buy ... " or "Nothing to buy"), and for each buy the four
   steps with the fund, the date, the stop-loss price and the last day to hold. A buy that would be held
   through an earnings report is flagged. Dates skip weekends and US market holidays.
3. **Trades in progress** — every buy signal is written down on the day (`~/.nrscanner/swings.db`) and
   followed as a practice trade with the fund's real prices: hold, day 3 of 10; sell at the next open; and
   how the finished ones did. Nothing is bought for you.
4. **Where the momentum is** — every stock that has a 2x fund trading more than $2 million a day, sorted
   into strong (buy the next dip), rising but not among the strongest, and not in an uptrend.
5. **Does this make money?** — the plan on every past trade since 2010 as a 2x position after costs: how
   often it won, a typical winner and loser, and what a small account would have made against simply
   holding the S&P 500. The plan has had an edge per trade but has not beaten the index. Buying new highs
   and tight 3–5% stops lost money in the same test.

Folded under **More detail**: every tested plan beside the same plan entered on a random strong day, a
tester for your own profit target, stop-loss and day limit, every practice trade (against the S&P 500 and
your own plan), and all of today's strong stocks with or without a fund. On the **Portfolio** page a 2x or
3x fund you hold is measured against the same plan.

Where the funds come from: Yahoo's fund screener lists every leveraged equity ETF; the stock each 2x fund
follows is read from the fund's name, and the pairing is then checked against prices (a fund that does not
move about twice its stock each day is dropped). "Strong" means among the top fifth of the 450 largest US
companies by six-month gain and still above a rising 50-day average; a stock outside those 450 that has a
2x fund is judged by the same cut-off and marked as not part of the test.

In the test each stock's 2x fund is simulated from the stock's own daily prices (most single-stock 2x funds
are only a few years old), with costs set to match real funds. The stock list is today's large companies,
which all survived, so every figure is better than a person would have got at the time. Earnings days are
not tested.

## How the scanner checks itself

A score is only worth acting on if the numbers under it are right, the answer would not flip on a small
change, you can see where it stands against other opinions, and the method has a record. Each report
answers those four questions in plain words (`src/nrscanner/trust/`).

1. **Are the numbers right?** Yahoo's figures are compared with the company's own filings at the US
   regulator (SEC EDGAR, `data.sec.gov`) for the same period and currency: sales, profit, total assets,
   shareholders' equity, cash from operations, earnings per share, the latest quarter and the share count.
   About ten further checks need no outside source: the balance sheet adds up, the price is current,
   market value equals price times shares, the last four quarters add up, nothing is impossible.
   - One figure far from the filing is usually a difference of definition (Yahoo strips one-off charges
     from operating profit; sales can be stated before or after royalties) and is shown as a note.
   - Two or more core figures far from the filing, or a broken basic check, mean the data itself is wrong:
     the report then says **"Can't say — the numbers do not check out"** and gives no buy answer.
   - Covers every US listing and Canadian companies that also file in the US (the big banks, Shopify,
     Enbridge, Canadian Natural, Telus ...). For a company that files only in Canada the report says so:
     nothing independent confirms those numbers.
   - Requests carry a generic client name and nothing about you. `NRSCANNER_NO_OFFICIAL=1` switches the
     cross-check off; it is skipped on its own if it has not answered within 15 seconds.
2. **Is the answer firm?** The score is recomputed with the share price one typical month higher and
   lower (the stock's own volatility) and with each of the seven pillar weights a quarter heavier and
   lighter. If the pass mark of 70 lies inside that range the result is **borderline**, and the answer
   says so instead of "yes" or "no". Of the 24 recorded companies, 4 sat on the pass mark (AMD, Apple,
   JPMorgan, Constellation Software): an ordinary month's price move would have flipped a plain
   pass / fail. A third re-run strips out every analyst forecast: a pass that exists only on forecasts
   is flagged.
3. **Do the professionals agree?** The analysts' consensus rating and price target, set next to the
   scanner's answer, with the reason when they differ.
4. **Has the scanner proved itself?** Every company in every scan is written to a local ledger
   (`~/.nrscanner/ledger.db`; set `NRSCANNER_HOME` to move it) on the day: score, answer, price, the
   plan's prices. Only the first scan of a company on a given day is kept, and nothing is ever edited.
   Once a call is 30 days old the Track record page grades it: the share's return against the market
   index over the same days, and for buy plans whether the order filled and whether the first target or
   the stop came first. It starts empty and means little before a few dozen graded calls.

None of this changes the score. It says how far the score can be relied on.

## Layout

```
src/nrscanner/
  data/           Yahoo Finance access (cached, retried), currency conversion, market backdrop
  fundamentals/   statements, facts, sector templates and curves, forensic checks, scoring
  valuation/      multiples, intrinsic models, fair-value blend
  technicals/     indicators, support/resistance, regime, trade plan (core/), report + chart (adapter)
  peers/          ticker resolution, competitor discovery
  verdict/        risk overlay, market regime, comparison, ranking, which one to choose (choose.py)
  trust/          official-filing cross-check, data checks, score range, second opinion, track-record ledger
  report/         the plain-English report and its PDF
  engine.py       one scan, start to finish      api.py  HTTP + live progress      cli.py  `nrscan`
  desktop.py      `nrscan open / stop / shortcut`: the desktop shortcut for macOS, Windows and Linux
  assets/         the app icon (.icns, .ico, .png)
  web/static/     the dashboard (plain HTML/CSS/JS, no build step)
tests/            offline tests; tests/fixtures holds 26 recorded companies
scripts/record_fixtures.py   re-record the fixtures from live data
```

Every threshold is a table, not code: scoring curves and pillar weights in
`fundamentals/templates.py`, valuation curves in `valuation/multiples.py`, model defaults in
`valuation/models.py`, trade-plan parameters in `technicals/core/config.py`, peer weights in
`peers/config.py`.

## After-hours and pre-market prices

For US listings the latest after-hours or pre-market trade is shown next to the regular close (Canadian
exchanges have no extended session). Scores, valuation and chart levels stay on the regular-session close,
because that is where the volume is and what daily bars are made of. The trade plan is checked against the
extended price: it warns you if the stock has already fallen through the stop, run past the first target,
dipped to the buy price, or simply moved more than 2% since the close.

## How much to trust it

Measured on 2026-11-16 (reproduce with `uv run python scripts/backtest_plans.py <output-folder>`):

- **Indicators are correct.** RSI, ATR, MACD, ADX, moving averages and Bollinger bands match independent
  textbook implementations to machine precision, and the engine cannot see future bars.
- **Trade plans have a thin edge at best.** Walk-forward test, 87 stocks, a plan every 10 sessions for three
  years (5,981 plans), stop assumed first on ambiguous days, no costs:
  - buy orders within 1.5 daily ranges of the market filled 53% of the time; the first target came before
    the stop 40% of the time; average result +0.08 times the amount risked;
  - orders further below the market filled 10% of the time, so the scanner now reports those as
    "wait for a pullback" instead of a buy order;
  - "wait: downtrend" predicted nothing: those stocks rose as often as the rest over the next 60 sessions.
  The sample is a rising market and today's survivors, so even these figures are optimistic. The plan's value
  is discipline (a defined entry, a capped loss), not prediction.
- **The fundamental score has not been backtested.** Yahoo only provides current fundamentals, so there is no
  evidence that companies scoring above 70 go on to outperform. The 70 line is a judgement. Every report says
  this, and the track record is how the evidence gets built from here on.
- **The headline inputs do check out.** Measured on 2026-11-18 on the 24 recorded companies: 22 could be
  compared with SEC filings. Total assets and operating cash flow matched the filing (within 1%) in all 22;
  profit and equity matched in 21 and were within 4% for the other (Manulife). The differences found were
  definitions, not errors: sales for a bank, two insurers and one oil producer (royalties), and operating profit
  where Yahoo leaves out one-off charges (Intel: -$23M on Yahoo's basis, -$2.2B as filed). For TSMC the newest
  year was not in the SEC's database yet, so the year before was checked. The two Canada-only filers
  (Constellation Software, Canopy Growth) could not be cross-checked at all.
- **Fair values lean conservative.** Across the recorded companies the median estimate was 23% below the
  market price. When the models are more than 2x away from the price, or from each other by more than 3x,
  the scanner says the fair value is unreliable instead of quoting it.

## Know the limits

- **Decision support, not advice.** A score is a structured opinion built from public numbers.
- **Data is Yahoo Finance** through an unofficial library: it can be delayed, wrong, throttled, or change
  without notice. Anything missing is shown as missing and lowers the confidence figure. The cross-check
  against SEC filings covers the headline figures, not every input to the score.
- **"Reliable" means the report matches the facts**, not that the share will go up. A high reliability
  rating on a company that fails the quality check is a trustworthy "no".
- Fair values depend on assumptions (4.5% equity risk premium, growth fading to 2–3%, consensus estimates).
  Open any model in the dashboard to see every input.
- REIT funds-from-operations is approximated from the statements; company-reported AFFO will differ.
- Charts use TradingView Lightweight Charts (Apache 2.0), vendored in `web/static/vendor/`.
