import pandas as pd
import pytest
from helpers import generate, settings

from btclab import strategy
from btclab.strategy import BUY, HOLD, SELL


def test_size_loses_exactly_the_risk():
    s = settings()
    m = strategy.position_size(1000, 60000, 58000, s)
    assert m * (60000 - 58000) == pytest.approx(1000 * s.risk_per_trade)


def test_size_respects_the_cap():
    s = settings()
    m = strategy.position_size(1000, 60000, 59990, s)  # a very close stop would give a huge amount
    assert m * 60000 <= 1000 * s.max_position_fraction + 1e-9


def test_invalid_stop_gives_zero_size():
    s = settings()
    assert strategy.position_size(1000, 60000, 61000, s) == 0


def test_stop_never_moves_down():
    s = settings()
    assert strategy.update_stop(58000, 57000, 500, s) == 58000
    assert strategy.update_stop(58000, 62000, 500, s) == 62000 - s.atr_multiplier * 500


def test_trend_start():
    s = settings()
    df = strategy.prepare(generate(800), s)
    for i in range(1, len(df)):
        if df.trend.iloc[i] != df.trend.iloc[i - 1]:
            assert df.trend_start.iloc[i] == df.time.iloc[i]
        else:
            assert df.trend_start.iloc[i] == df.trend_start.iloc[i - 1]


def test_decision_rules():
    last = pd.Series({"trend": True, "trend_start": 1000})
    assert strategy.decide(last, False, None)[0] == BUY
    assert strategy.decide(last, False, 999)[0] == BUY      # exited in an earlier trend
    assert strategy.decide(last, False, 1000)[0] == HOLD    # stopped out in this trend
    assert strategy.decide(last, True, None)[0] == HOLD
    ended = pd.Series({"trend": False, "trend_start": 2000})
    assert strategy.decide(ended, True, None)[0] == SELL
    assert strategy.decide(ended, False, None)[0] == HOLD


def test_backtest_accounting_is_consistent():
    from btclab.backtester import run

    s = settings()
    r = run(generate(2500), s)
    o = r.summary
    assert o["trades"] > 5
    # P&L of closed trades + value of the open position = final equity
    if not o["open_at_end"]:
        assert s.starting_capital + r.trades["pnl"].sum() == pytest.approx(o["final_equity"], abs=0.01)
    # Stop exits should not lose much more than ~1% except in gaps
    stops = r.trades[r.trades["reason"] == "stop"]
    assert (stops["pnl"] > -s.starting_capital * s.risk_per_trade * 2.5).all()


def test_trading_capital():
    assert strategy.trading_capital(1500, settings(capital_mode="compound")) == 1500
    assert strategy.trading_capital(1500, settings(capital_mode="fixed")) == 1000
    assert strategy.trading_capital(800, settings(capital_mode="fixed")) == 800  # shrinks after losses


def test_start_of_day_equity_is_yesterdays_last_record():
    from btclab.journal import DAY_MS, Journal

    j = Journal(":memory:")
    today = 100 * DAY_MS
    j.record_equity(today - 3_600_000, 1000, 1)   # last night
    j.record_equity(today + 3_600_000, 950, 1)    # loss from a stop on today's first run
    assert j.start_of_day_equity(today + 7_200_000) == 1000


def test_small_budget_backtest_skips_buys():
    from btclab.backtester import run

    s = settings(starting_capital=20.0)
    r = run(generate(2500, start_price=80000), s)
    assert r.summary["skipped_small_budget"] > 0
