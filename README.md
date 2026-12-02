# BTC Strategy Lab

A rule-based Bitcoin (BTC/USDT) trading bot **and** the testing framework to judge it honestly.
Built as a learning project: the goal is not "a bot that prints money" but a system that shows,
with out-of-sample evidence, whether a strategy actually beats simply holding.

> Educational project. Not financial advice, no profit is promised.
> Before using real money: run the lab, run a 2–3 month paper trial, and only start with an
> amount you can afford to lose completely.

## What's inside

| File | What it does |
|---|---|
| `bot.py` | Runs every 4 hours with the selected strategy (paper, Binance Demo Mode, testnet or live) |
| `lab.py` | Races every candidate against buy-and-hold, DCA and the original bot, with walk-forward testing |
| `trial_check.py` | Pass/fail check for a 2–3 month paper trial |
| `backtest.py` | Quick backtest of a single strategy |
| `dashboard.py` | Streamlit dashboard: bot status, lab results, backtests |

## Suggested workflow

```bash
./setup.sh                                  # 1. virtual environment + dependencies
.venv/bin/python lab.py                     # 2. race the candidates (downloads data the first time)
# 3. based on the result, set strategy, starting_capital and risk limits in config.toml
sudo ./systemd/install-systemd.sh           # 4. trial: run automatically every 4 hours (demo or paper)
.venv/bin/python trial_check.py             # 5. after 60–90 days, check the trial
```
Only if everything passes: a few weeks live with the smallest amount (e.g. 25 USD).

## Strategy candidates

Set `strategy = "..."` in `config.toml`. Parameters come from published research and were deliberately **not** optimized.

| Name | Rule | Decides | Stop |
|---|---|---|---|
| `ema_trend` | Original bot: buy when 4h EMA20 > EMA50, sell when the trend ends. 1% risk per trade | Every 4 hours | 2.5×ATR trailing, on the exchange |
| `ema_trend_sma50` | ema_trend + new entries only while the daily close > daily SMA(50) | Every 4 hours | Same as ema_trend |
| `ema_trend_ema150` | ema_trend + daily EMA(150) filter | Every 4 hours | Same as ema_trend |
| `momentum_28d` | Weekly: hold BTC if the last 28 days' return is positive, otherwise USDT | Weekly (Monday close) | None |
| `momentum_28d_stop` | momentum_28d + catastrophe stop 3×daily ATR below the entry | Weekly | Fixed, on the exchange |
| `breakout_ensemble` | Vote of breakouts at 9 lengths (5–360 days), 25% volatility target, scaled position | Daily | Lowest active signal stop, on the exchange |

Why these: the original bot works on fast (3–8 day) signals, where the research evidence is weakest,
and pays 0.2% in fees on every round trip. The slower candidates move to the 1–4 week horizon where the
evidence is stronger, and they cope better with a laptop that sleeps. The lab decides which is better.

**Risk guard note:** `max_drawdown_limit` (default 15%) stops new buys after the equity falls this far
from its peak. Normal drawdowns of the momentum and breakout strategies can be larger (the lab reports
them). If you run a trial with those, set the limit from the lab's numbers; otherwise the bot stops at
the first normal drawdown.

## The lab

```bash
.venv/bin/python lab.py                 # 4h data from Binance since 2017 (cached)
.venv/bin/python lab.py --unlock        # AT THE VERY END, once
.venv/bin/python lab.py --csv file.csv  # offline
```

How it works:
- **The last 12 months are locked.** Nothing is chosen by looking at this period. It is opened only once, at the end, for the finalist.
- **Walk-forward:** a variant is chosen on 2 years of data, tested on the next 6 months, then everything
  shifts by 6 months and repeats. Results come only from these "unseen" 6-month pieces.
- **Benchmarks:** buy-and-hold, DCA (each window starts in cash, equal buys every week) and the original bot.
- **Trial log** (`results/trial_log.csv`): every variant ever tested is recorded. The more things you try,
  the more likely one looks good by luck; the Deflated Sharpe Ratio corrects for that. Each time you
  change the strategy code and try again, the count grows. That is on purpose.

An 8-point scorecard for every candidate:

| # | Criterion | Pass condition |
|---|---|---|
| 1 | Return per unit of risk | Sharpe and Calmar not lower than buy-and-hold, DCA and the original bot |
| 2 | Drawdown | Max drawdown at most 60% of buy-and-hold's |
| 3 | Robust to costs | At 2× costs, Sharpe is still not lower than buy-and-hold's |
| 4 | Parameter plateau | With all lengths changed by ±25%, Sharpe stays positive and keeps at least 70% |
| 5 | Concentration | No single trade or single 6 months makes more than 50% of the profit |
| 6 | Selection correction | Deflated Sharpe Ratio ≥ 0.95 |
| 7 | 2022 bear market | Loses at most half of what buy-and-hold lost |
| 8 | Locked 12 months | Inside the expected bootstrap band, drawdown no worse than buy-and-hold |

**If no candidate passes**, the honest answer is: keep the original bot, or use DCA / buy-and-hold. That is a useful finding too.

Terms: *Sharpe* = return / volatility. *Calmar* = annual return / max drawdown.
*DSR* = probability that the result is not luck, given how many strategies were tried.

Example output on synthetic data (`tools/synthetic_data.py`, not real prices):

```
                   CAGR    Max DD  Sharpe  Calmar  Avg BTC  Sells
buy_hold          -7.9%    -78.6%    0.14   -0.10        —      —
dca              +36.6%    -51.4%    1.11    0.71        —      —
trend             -0.8%    -10.4%   -0.13   -0.08       4%     74
trend_filter      -1.6%     -9.8%   -0.33   -0.16       3%     55
momentum         +41.6%    -33.4%    1.09    1.25      51%     20
breakout          +8.7%    -21.7%    0.67    0.40      16%     34

== momentum: FAILED   (chosen variants: momentum_28d×4, momentum_28d_stop×3)
  ✗ 1. Return per unit of risk: Sharpe 1.09, Calmar 1.25 | buy_hold: 0.14/-0.10, dca: 1.11/0.71, ...
  ✓ 2. Drawdown: 33.4% (limit: buy & hold 78.6% × 0.6 = 47.1%)
  ✓ 3. Robust to costs: 2× cost Sharpe 1.02, 3× 0.98 (buy & hold 0.14)
  ✓ 4. Parameter plateau: momentum_28d: base 1.09, ×0.75 0.88, ×1.25 0.79 (must keep at least 70%)
  ✗ 5. Concentration: best trade / net profit = 74.4%, best 6 months / total = 72.0% (both at most 50%)
  ✗ 6. Selection correction (DSR): DSR 0.57 (at least 0.95), number of trials N=14, ...
```

The best-looking candidate still fails: most of its profit came from one trade, and after
correcting for the number of trials its Sharpe ratio could be luck. This is exactly what the lab is for.

## The trial (2–3 months)

**Which environment?** `config.toml` -> `mode`:
- `"demo"` (recommended): Binance Demo Mode. Fake balance, near-real prices, exactly the same rules as live.
  Keys: https://demo.binance.com -> API Management. Put them in `.env` as `DEMO_API_KEY`, `DEMO_API_SECRET`.
- `"paper"`: sends no orders at all, simulates on your computer with real prices. No keys needed.
- `"testnet"`: prices are independent of the real market and reset monthly. Only for testing the order flow.

The trial **does not measure profitability.** Even a genuinely good strategy loses money over 3 months
roughly one time in three. The trial measures whether the code, the orders, the stop and the sleep schedule work:

```bash
.venv/bin/python trial_check.py
```

| Check | PASS when |
|---|---|
| Signal match | Every buy/sell matches a backtest replayed on the same candles (at most 24 h late because of sleep) |
| Execution quality | Median slippage ≤ the assumption (0.05%), 90th percentile ≤ 2× (measured on demo/testnet) |
| Operations | While a position is open, the stop is always on the exchange |
| Exchange rules | No rejected orders, no unsellable balances |
| Tracking error | Live P&L vs the backtest differs by less than the cost budget |
| Sanity bound | Return and drawdown inside the lab's 90-day expected band |

Rules: note the code version and settings at the start. If the strategy or a parameter changes during the
trial, the trial starts again (back up and delete the old `data/<mode>.db`).
**Making money does not mean "pass" and losing money does not mean "fail".**

## Capital and budget

- `capital_mode = "compound"`: continues with the current equity (positions grow after profits).
  `"fixed"`: uses at most `starting_capital`; profits wait on the side.
- The bot only knows its own budget (`starting_capital` + realized P&L) and never touches other money in the account.
- On Binance the minimum order is ~5 USDT and BTC moves in 0.00001 steps. The stop order must follow the
  same rule. The bot **skips** any buy that would break it and writes the reason to the decisions table.
  With 25–50 USD: the 1% risk rule sometimes blocks ema_trend buys; for breakout_ensemble use
  `breakout_levels = 2` (around 25 USD).

## Setup and scheduling (Linux with systemd)

```bash
./setup.sh
sudo ./systemd/install-systemd.sh          # uninstall: sudo ./systemd/install-systemd.sh --uninstall
systemctl list-timers btc-bot.timer
journalctl -u btc-bot.service -f
```
- Runs 1 minute after every 4-hour candle closes (00:01, 04:01, ... UTC).
- **Wakes** the computer if it is asleep; when done, puts it back to sleep **if the lid is closed**.
- A run missed while the computer was off happens at the next start-up. It cannot run while waiting at a disk-encryption prompt.
- If you move the project folder, run `install-systemd.sh` again.
- Do **not** run the bot with sudo (files would belong to root); the bot refuses to.

## Everyday use

| You want to | Command |
|---|---|
| See the status | `.venv/bin/python bot.py --status` |
| Open the dashboard | `.venv/bin/streamlit run dashboard.py` |
| Stop opening new trades | `touch STOP` (resume: `rm STOP`) |
| Close the open position now | `.venv/bin/python bot.py --close-all` |
| Drawdown limit hit, reviewed, continue | `.venv/bin/python bot.py --reset-peak` |
| Quick test of one strategy | `.venv/bin/python backtest.py --start 2021-01-01 --strategy momentum_28d_stop` |
| Run the tests | `.venv/bin/python -m pytest -q tests` |

Database: `data/<mode>.db` (SQLite). Tables: `trades`, `decisions`, `equity`, `position`, `state`.
Open it **read-only** in a tool like DBeaver while the bot is scheduled.

## Before using real money

- [ ] Lab: the chosen candidate passed items 1–7, the locked 12 months were opened once and item 8 passed too
      (or you consciously stayed with the original bot / DCA).
- [ ] Trial: at least 60–90 days and `trial_check.py` PASSED.
- [ ] You checked which exchanges you can legally use and how crypto is taxed where you live.
- [ ] The API key has **withdrawals disabled** and an IP restriction.
- [ ] `config.toml`: `mode = "live"`, `live_money_confirmed = true`, a small `starting_capital`.

## Engineering details

- The live bot and the backtest engine share the same strategy code; a test checks that a paper bot run
  candle by candle makes **exactly the same trades with the same P&L** as the backtest.
- Look-ahead test: cutting off future data never changes past decisions.
- Exchange-side stop-loss orders, so protection keeps working while the laptop sleeps.
- Order safety: a network error never causes a duplicate order (the order is looked up by its client ID);
  exchange minimums and step sizes are respected; rounding dust is carried over to the next buy.
- Risk guard: kill-switch file, daily loss limit, max drawdown limit.
- 61 tests that run offline against a simulated exchange.

## Known limitations

- The exchange stop is a stop-limit order: in a very fast drop it may not fill; the bot notices on the next
  run and sells at market. Backtests do not show this risk.
- Backtests and the lab do not apply the risk guard's daily/drawdown limits; they measure only the strategy.
- The lab runs each variant once over the whole period and stitches the test windows together (a common approximation).
- breakout_ensemble's signal definition is an adaptation from a paper summary: no leverage, one coin, spot only.
- Live, at most ~166 days of 4h candles and ~2.7 years of daily candles are fetched; for very long trends
  the trend start is remembered from earlier runs.
- Fees paid in BNB are not included in the P&L.

## Project structure

```
bot.py, lab.py, trial_check.py, backtest.py, dashboard.py, config.toml
btclab/
  strategies.py     Strategy candidates (the bot and the backtest use the same code)
  backtester.py     Backtest engine (exactly the same rules as the live bot)
  lab.py            Walk-forward, DSR, bootstrap, scorecards
  risk.py           Risk guard
  exchange.py       Paper and Binance (demo/testnet/live) orders
  data.py, journal.py, settings.py, strategy.py
systemd/            Timer installation
tools/              Synthetic data generator (offline runs)
tests/              Tests (no internet needed; Binance is simulated)
```

## Built with
Python · pandas · NumPy · ccxt · SQLite · Streamlit · pytest · systemd
