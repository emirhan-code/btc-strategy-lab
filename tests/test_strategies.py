"""Rules of the strategy candidates and honesty of the backtest engine."""
import numpy as np
import pandas as pd
import pytest
from helpers import DUR_MS, generate, settings

from btclab.backtester import run
from btclab.strategies import STRATEGIES, BreakoutEnsemble, create, daily_index, to_daily

DAY = 86_400_000


@pytest.fixture(scope="module")
def data():
    return generate(4200, seed=5)


@pytest.mark.parametrize("name", list(STRATEGIES))
def test_no_look_ahead(data, name):
    """Cutting the data later on must not change past decisions (no peeking into the future)."""
    s = settings(strategy=name)
    full = run(data, s)
    k = 3800
    short = run(data.iloc[:k], s)
    limit = int(data.time.iloc[k - 2])
    a = full.equity[full.equity.time < limit].reset_index(drop=True)
    b = short.equity[short.equity.time < limit].reset_index(drop=True)
    pd.testing.assert_frame_equal(a, b)


@pytest.mark.parametrize("name", list(STRATEGIES))
def test_accounting_is_consistent(data, name):
    s = settings(strategy=name)
    r = run(data, s)
    assert r.summary["trades"] > 0
    if not r.summary["open_at_end"]:
        pnl = r.trades.loc[r.trades.side == "SELL", "pnl"].sum()
        assert s.starting_capital + pnl == pytest.approx(r.summary["final_equity"], abs=0.01)
    assert (r.equity["exposure"] <= 1.0 + 1e-9).all()  # no leverage: cash never goes negative


def daily_to_4h(closes, start=1_640_995_200_000):
    """Six identical 4-hour candles for each day."""
    rows = []
    for d, c in enumerate(closes):
        for j in range(6):
            t = start + d * DAY + j * DUR_MS
            rows.append((t, c, c, c, c, 1.0))
    return pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "volume"])


def test_breakout_rules():
    s = settings(strategy="breakout_ensemble")
    rising = list(1000 * 1.001 ** np.arange(500))  # calm, steady rise
    d4 = daily_to_4h(rising + [500.0])             # sharp crash on the last day
    dd = to_daily(d4)
    st = BreakoutEnsemble(s)
    st.prepare(d4, dd)
    assert st.count[499] == 9 and st.target[499] == 1.0   # all nine signals on, low volatility -> full level
    assert st.stop[499] < rising[499]
    assert st.count[500] == 0 and st.target[500] == 0.0   # all close in the crash


def test_breakout_level_rounding():
    b3, b2 = BreakoutEnsemble(settings(breakout_levels=3)), BreakoutEnsemble(settings(breakout_levels=2))
    assert b3.round_level(0.5) == pytest.approx(1 / 3)   # ties go to the smaller level
    assert b3.round_level(0.6) == pytest.approx(2 / 3)
    assert b3.round_level(0.1) == 0.0
    assert b2.round_level(0.5) == 0.5 and b2.round_level(0.2) == 0.0


def test_momentum_trades_only_weekly(data):
    r = run(data, settings(strategy="momentum_28d"))
    t = pd.to_datetime(r.trades.time, unit="ms", utc=True)
    # Decision when the Monday daily candle closes, trade at the Tuesday 00:00 UTC open
    assert ((t.dt.day_of_week == 1) & (t.dt.hour == 0)).all()


def test_momentum_stop_waits_for_next_week(data):
    r = run(data, settings(strategy="momentum_28d_stop"))
    tr = r.trades.reset_index(drop=True)
    stops = tr.index[tr.reason == "stop"]
    assert len(stops) > 0
    for i in stops:
        later = tr[(tr.index > i) & (tr.side == "BUY")]
        if len(later):
            stop_t = pd.to_datetime(tr.time[i], unit="ms", utc=True)
            buy_t = pd.to_datetime(later.time.iloc[0], unit="ms", utc=True)
            assert buy_t.weekday() == 1 and buy_t > stop_t


def test_regime_filter_blocks_entries(data):
    s = settings(strategy="ema_trend_sma50")
    st = create("ema_trend_sma50", s)
    r = run(data, s, st)
    d4 = data.sort_values("time").reset_index(drop=True)
    dd = to_daily(d4)
    i1d = daily_index(d4.time.to_numpy(), DUR_MS, dd.time.to_numpy())
    time_idx = {t: i for i, t in enumerate(d4.time)}
    buys = r.trades[r.trades.side == "BUY"]
    assert len(buys) > 0
    for t in buys.time:
        decision_candle = time_idx[t - DUR_MS]
        assert st.regime[i1d[decision_candle]]


def test_cost_stress_makes_results_worse(data):
    s = settings(strategy="ema_trend")
    r1, r3 = run(data, s), run(data, s, cost_multiplier=3.0)
    assert r3.summary["total_fees"] > r1.summary["total_fees"]
    assert r3.summary["final_equity"] < r1.summary["final_equity"]
