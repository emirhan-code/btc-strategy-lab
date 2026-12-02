# BTC Strategy Lab

A rule-based Bitcoin trading bot **and** the testing framework to judge it honestly.
Built as a learning project: the goal is not "a bot that prints money" but a system
that shows, with out-of-sample evidence, whether a strategy beats simply holding.

> Educational project. Not financial advice. No strategy here is claimed to be profitable.

## What's inside

| Part | What it does |
|---|---|
| `bot.py` | Runs every 4 hours (systemd timer, can wake a sleeping laptop), places orders on Binance (paper, Demo Mode, testnet or live) |
| `laboratuvar.py` | Strategy lab: walk-forward comparison of all candidates vs. buy-and-hold and DCA |
| `deneme_kontrol.py` | Pass/fail check for a 2–3 month paper trial (signal reconciliation, slippage, stop coverage) |
| `backtest.py` | Quick single-strategy backtest |
| `panel.py` | Streamlit dashboard for the bot, the lab and backtests |

### Strategy candidates
| Name | Rule |
|---|---|
| `aday0` | 4h EMA20/EMA50 trend + 2.5×ATR trailing stop, 1% risk per trade |
| `aday1a/1b` | aday0 + daily regime filter (close above SMA50 / EMA150) |
| `aday2a/2b` | Weekly 28-day time-series momentum (2b adds a 3×ATR catastrophe stop) |
| `aday3` | Ensemble of 9 Donchian breakouts (5–360 days) with 25% volatility targeting |

Parameters come from published research and were deliberately **not** optimized.

## How strategies are judged
- **Locked final 12 months** — only opened once, at the very end.
- **Walk-forward:** 2-year training (variant selection only), 6-month out-of-sample test, 6-month step.
- **Benchmarks:** buy-and-hold, dollar-cost averaging, and the original bot.
- **Robustness:** 2×/3× cost stress, ±25% parameter plateau, concentration check,
  block bootstrap, and a **Deflated Sharpe Ratio** using a persistent trial log
  (every tested variant increases the bar).
- An 8-point pass/fail table per candidate. If none pass, the honest answer is "keep it simple".

## Engineering details
- The live bot and the backtest engine share the same strategy code; a test checks that
  a paper bot run candle-by-candle produces **exactly the same trades** as the backtest.
- Look-ahead test: truncating future data never changes past decisions.
- Exchange-side stop-loss orders, so protection works while the laptop sleeps.
- Order safety: network errors never cause duplicate orders (client order IDs are looked up),
  exchange minimums and step sizes are respected, rounding dust is carried over.
- Risk guard: kill-switch file, daily loss limit, max drawdown limit.
- 61 tests, run offline against a simulated exchange: `python -m pytest -q tests`

## Quick start (offline)

```bash
./kur.sh                                              # venv + dependencies
.venv/bin/python araclar/sentetik_veri.py veri/ornek.csv
.venv/bin/python laboratuvar.py --csv veri/ornek.csv  # lab on synthetic data
.venv/bin/streamlit run panel.py
```

With internet access, `laboratuvar.py` downloads Binance BTC/USDT 4h data since 2017.

**Note:** code comments, identifiers and the detailed guide (`README.tr.md`) are in Turkish.

## Built with
Python · pandas · NumPy · ccxt · SQLite · Streamlit · pytest · systemd
