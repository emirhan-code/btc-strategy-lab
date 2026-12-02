"""Runs the bot on fake data, moving the clock forward candle by candle."""
import numpy as np
import pytest
from helpers import DUR_MS, FakeBinance, generate, settings

from bot import Bot
from btclab import strategy
from btclab.backtester import run as backtest
from btclab.data import CsvData
from btclab.exchange import BinanceExchange, PaperExchange
from btclab.journal import Journal
from btclab.risk import RiskGuard

MINUTE = 60_000


def paper_setup(tmp_path, df, **overrides):
    s = settings(**overrides)
    start = int(df.time.iloc[strategy.warmup_candles(s) + 60]) + MINUTE
    data = CsvData(df, "4h", start)
    journal = Journal(":memory:")
    bot = Bot(s, data, PaperExchange(s, data), journal, RiskGuard(s, journal, tmp_path / "STOP"))
    return s, data, journal, bot, start


def test_paper_mode_long_simulation(tmp_path):
    """The accounting must stay consistent even when the computer is randomly off."""
    df = generate(2200, seed=3)
    s, data, journal, bot, start = paper_setup(tmp_path, df)
    rng = np.random.default_rng(1)
    previous_stop = None
    for i in range(1500):
        data.advance(start + i * DUR_MS)
        if rng.random() < 0.35:  # computer off/asleep, this run was missed
            continue
        bot.run()
        pos = journal.position()
        if pos and previous_stop is not None and pos.opened_at == previous_stop[0]:
            assert pos.stop >= previous_stop[1] - 1e-9, "the stop must not move down"
        previous_stop = (pos.opened_at, pos.stop) if pos else None

    trades = journal.db.execute("SELECT side, pnl FROM trades ORDER BY id").fetchall()
    sides = [side for side, _ in trades]
    assert len(sides) > 10
    assert all(sides[i] != sides[i + 1] for i in range(len(sides) - 1)), "BUY/SELL must alternate"
    total_pnl = sum(p for _, p in trades if p is not None)
    assert journal.realized_equity(s.starting_capital) == pytest.approx(s.starting_capital + total_pnl)
    reasons = {r[0] for r in journal.db.execute("SELECT reason FROM trades WHERE side='SELL'")}
    assert "stop" in reasons


def test_bot_that_never_misses_matches_the_backtest(tmp_path):
    df = generate(1800, seed=5)
    s, data, journal, bot, start = paper_setup(tmp_path, df)
    steps = len(df) - (strategy.warmup_candles(s) + 62)
    for i in range(steps):
        data.advance(start + i * DUR_MS)
        bot.run()
    bot_result = journal.db.execute("SELECT equity FROM equity ORDER BY time DESC LIMIT 1").fetchone()[0]

    # Backtest of the same period (starting at the candle of the bot's first decision)
    first = int(df.time.iloc[strategy.warmup_candles(s) + 59])
    bt = backtest(df[df.time >= first - strategy.warmup_candles(s) * DUR_MS], s)
    assert bot_result == pytest.approx(bt.summary["final_equity"], rel=0.01)


def test_stop_file_blocks_new_trades(tmp_path):
    df = generate(1500, seed=3)
    s, data, journal, bot, start = paper_setup(tmp_path, df)
    (tmp_path / "STOP").write_text("")
    actions = []
    for i in range(400):
        data.advance(start + i * DUR_MS)
        actions.append(bot.run())
    assert "BUY" not in actions
    assert "BLOCKED" in actions


def test_close_all(tmp_path):
    df = generate(1500, seed=3)
    s, data, journal, bot, start = paper_setup(tmp_path, df)
    i = 0
    while journal.position() is None:
        data.advance(start + i * DUR_MS)
        bot.run()
        i += 1
    bot.run(close_all=True)
    assert journal.position() is None
    assert journal.db.execute("SELECT reason FROM trades ORDER BY id DESC").fetchone()[0] == "manual"


# ----------------------------------------------------------------- Binance (with a fake exchange)
def binance_setup(tmp_path, df, **fake):
    s = settings(mode="testnet")
    start = int(df.time.iloc[strategy.warmup_candles(s) + 60]) + MINUTE
    data = CsvData(df, "4h", start)
    ex = FakeBinance(**fake)
    exchange = BinanceExchange(s, client=ex)
    journal = Journal(":memory:")
    bot = Bot(s, data, exchange, journal, RiskGuard(s, journal, tmp_path / "STOP"))
    return s, data, ex, journal, bot, start


def until_first_buy(data, ex, journal, bot, start):
    for i in range(1000):
        data.advance(start + i * DUR_MS)
        ex.clock = data.now_ms()
        ex.set_price(data.price())
        bot.run()
        if journal.position():
            return i
    raise AssertionError("no buy happened")


def test_binance_buy_places_exchange_stop_and_closes_when_hit(tmp_path):
    df = generate(1500, seed=3)
    s, data, ex, journal, bot, start = binance_setup(tmp_path, df)
    i = until_first_buy(data, ex, journal, bot, start)
    pos = journal.position()
    stops = ex.open_stops()
    assert len(stops) == 1
    assert stops[0]["amount"] == pytest.approx(pos.amount)
    assert stops[0]["stopPrice"] == pytest.approx(pos.stop, abs=0.01)
    assert stops[0]["price"] < stops[0]["stopPrice"]

    # The price crashes while the computer is off: the stop works on the exchange
    ex.clock = data.now_ms() + 3600_000
    ex.set_price(pos.stop * 0.997)
    data.advance(start + (i + 1) * DUR_MS)
    bot.run()
    assert journal.position() is None
    reason, pnl, t = journal.db.execute("SELECT reason, pnl, time FROM trades ORDER BY id DESC").fetchone()
    assert reason == "stop"
    assert t == ex.clock  # the moment it filled, not the moment it was placed
    assert -s.starting_capital * s.risk_per_trade * 2 < pnl < 0


def test_network_error_does_not_buy_twice(tmp_path):
    df = generate(1500, seed=3)
    s, data, ex, journal, bot, start = binance_setup(tmp_path, df)
    # The response to the buy order is lost to a network error (but the order did reach the exchange)
    original = ex.create_order

    def broken(*args, **kw):
        if args[1] == "market" and args[2] == "buy":
            ex.network_error_on_next_order = True
        return original(*args, **kw)

    ex.create_order = broken
    until_first_buy(data, ex, journal, bot, start)
    buys = [o for o in ex.orders.values() if o["type"] == "market" and o["side"] == "buy"]
    assert len(buys) == 1
    assert len(ex.open_stops()) == 1


def test_cancelled_stop_is_placed_again(tmp_path):
    df = generate(1500, seed=3)
    s, data, ex, journal, bot, start = binance_setup(tmp_path, df)
    i = until_first_buy(data, ex, journal, bot, start)
    ex.cancel_order(ex.open_stops()[0]["id"], s.symbol)  # e.g. cancelled by hand
    assert ex.open_stops() == []
    data.advance(start + (i + 1) * DUR_MS)
    ex.set_price(data.price())
    bot.run()
    if journal.position():  # if the trend did not end, the position must continue with its stop
        assert len(ex.open_stops()) == 1


def test_testnet_reset_removes_position_from_journal(tmp_path):
    df = generate(1500, seed=3)
    s, data, ex, journal, bot, start = binance_setup(tmp_path, df, btc=0.0)
    i = until_first_buy(data, ex, journal, bot, start)
    # Testnet was reset: orders and balances are gone
    ex.orders.clear()
    ex.balance["BTC"] = {"free": 0.0, "used": 0.0}
    data.advance(start + (i + 1) * DUR_MS)
    ex.set_price(data.price())
    bot.run()
    assert journal.position() is None
    assert journal.db.execute("SELECT reason FROM trades ORDER BY id DESC").fetchone()[0] == "missing"


def test_unfilled_stop_in_a_crash_sells_at_market(tmp_path):
    df = generate(1500, seed=3)
    s, data, ex, journal, bot, start = binance_setup(tmp_path, df)
    i = until_first_buy(data, ex, journal, bot, start)
    pos = journal.position()
    ex.set_price(pos.stop * 0.95)  # sharp drop below the limit: the stop order does not fill
    assert len(ex.open_stops()) == 1
    data.advance(start + (i + 1) * DUR_MS)
    bot.run()
    assert journal.position() is None
    assert ex.open_stops() == []
    assert journal.db.execute("SELECT reason FROM trades ORDER BY id DESC").fetchone()[0] == "stop_gapped"


# ----------------------------------------------------------------- capital mode and small budgets
def first_buy_value(tmp_path, mode):
    df = generate(1500, seed=3)
    s, data, journal, bot, start = paper_setup(tmp_path, df, capital_mode=mode)
    with journal.db:  # as if 500 USDT profit had been made before
        journal.db.execute("INSERT INTO trades (time, side, reason, pnl) VALUES (0, 'SELL', 'test', 500)")
    for i in range(1000):
        data.advance(start + i * DUR_MS)
        bot.run()
        if journal.position():
            return journal.db.execute("SELECT value FROM trades WHERE side='BUY'").fetchone()[0]
    raise AssertionError("no buy happened")


def test_compound_mode_trades_profits_fixed_mode_does_not(tmp_path):
    compound = first_buy_value(tmp_path, "compound")
    fixed = first_buy_value(tmp_path, "fixed")
    assert compound / fixed == pytest.approx(1500 / 1000, rel=0.02)


def small_budget_checks(journal, s):
    pos = journal.position()
    if pos:
        assert pos.amount * pos.stop * (1 - s.stop_limit_buffer) >= s.min_notional
    dust = float(journal.get_state("dust", 0))
    assert 0 <= dust < s.amount_step


def test_small_budget_paper(tmp_path):
    """~20 USDT with BTC around 80k USD: buys that would hit the exchange minimum must be skipped."""
    df = generate(2000, seed=3, start_price=80000)
    s, data, journal, bot, start = paper_setup(tmp_path, df, starting_capital=20.0)
    actions = []
    for i in range(1500):
        data.advance(start + i * DUR_MS)
        actions.append(bot.run())
        small_budget_checks(journal, s)
    notes = [r[0] for r in journal.db.execute("SELECT note FROM decisions WHERE decision='BLOCKED'")]
    assert any("Budget too small" in x for x in notes)
    reasons = {r[0] for r in journal.db.execute("SELECT reason FROM trades WHERE side='SELL'")}
    assert not reasons & {"missing", "unsellable", "stop_failed"}


def test_small_budget_binance_respects_exchange_minimum(tmp_path):
    df = generate(2000, seed=3, start_price=80000)
    s = settings(mode="testnet", starting_capital=25.0)  # very close to the minimum
    start = int(df.time.iloc[strategy.warmup_candles(s) + 60]) + MINUTE
    data = CsvData(df, "4h", start)
    ex = FakeBinance(price=80000)
    journal = Journal(":memory:")
    bot = Bot(s, data, BinanceExchange(s, client=ex), journal,
              RiskGuard(s, journal, tmp_path / "STOP"))
    actions = []
    for i in range(1200):
        data.advance(start + i * DUR_MS)
        ex.clock = data.now_ms()
        ex.set_price(data.price())
        actions.append(bot.run())
        assert actions[-1] != "BUY+SELL"
        if journal.position():
            assert len(ex.open_stops()) == 1
    assert "BUY" in actions and "BLOCKED" in actions
    small_budget_checks(journal, s)


def test_after_a_long_shutdown_the_first_stop_candle_is_found(tmp_path):
    df = generate(2400, seed=3)
    s, data, journal, bot, start = paper_setup(tmp_path, df)
    i = 0
    while journal.position() is None:
        data.advance(start + i * DUR_MS)
        bot.run()
        i += 1
    pos = journal.position()
    last_processed = int(journal.get_state("last_processed_candle"))
    after = df[df.time > last_processed]
    expected = int(after[after.low <= pos.stop].time.iloc[0])
    data.advance(start + (i + 400) * DUR_MS)  # off for ~67 days
    bot.run()
    t, reason = journal.db.execute(
        "SELECT time, reason FROM trades WHERE side='SELL' ORDER BY id LIMIT 1").fetchone()
    assert (t, reason) == (expected, "stop")


# ----------------------------------------------------------------- every candidate: live bot = backtest
from btclab.strategies import STRATEGIES  # noqa: E402


@pytest.fixture(scope="module")
def shared_data():
    return generate(3500, seed=5)


@pytest.mark.parametrize("name", list(STRATEGIES))
def test_bot_and_backtest_make_the_same_trades(tmp_path, shared_data, name):
    """A paper bot that never misses a run must make the same trades with the same P&L as the backtest engine."""
    s = settings(strategy=name, daily_loss_limit=1.0, max_drawdown_limit=1.0)  # guard off: only the strategy
    first = int(backtest(shared_data, s).equity.time.iloc[0]) + DUR_MS
    last = min(first + 450 * DUR_MS, int(shared_data.time.iloc[-1]))
    data = CsvData(shared_data, "4h", first + MINUTE)
    journal = Journal(":memory:")
    bot = Bot(s, data, PaperExchange(s, data), journal, RiskGuard(s, journal, tmp_path / "STOP"))
    t = first
    while t <= last:
        data.advance(t + MINUTE)
        bot.run()
        t += DUR_MS
    bt = backtest(shared_data[shared_data.time <= last], s)
    live = journal.db.execute("SELECT pnl FROM trades WHERE side='SELL' ORDER BY id").fetchall()
    engine = bt.trades[(bt.trades.side == "SELL") & (bt.trades.time <= last)]["pnl"].tolist()
    assert [round(p, 6) for (p,) in live] == [round(p, 6) for p in engine]
    live_buys = journal.db.execute("SELECT COUNT(*) FROM trades WHERE side='BUY'").fetchone()[0]
    assert live_buys == int(((bt.trades.side == "BUY") & (bt.trades.time <= last)).sum())
    assert live_buys > 0


@pytest.mark.parametrize("name,expects_stop", [("breakout_ensemble", True), ("momentum_28d", False),
                                               ("momentum_28d_stop", True)])
def test_binance_scaled_and_stopless_strategies(tmp_path, shared_data, name, expects_stop):
    s = settings(mode="testnet", strategy=name, starting_capital=50.0, max_drawdown_limit=1.0)
    first = int(backtest(shared_data, s).equity.time.iloc[0]) + DUR_MS
    data = CsvData(shared_data, "4h", first + MINUTE)
    ex = FakeBinance(price=float(shared_data.open.iloc[0]))
    journal = Journal(":memory:")
    bot = Bot(s, data, BinanceExchange(s, client=ex), journal, RiskGuard(s, journal, tmp_path / "STOP"))
    actions = []
    for i in range(500):
        data.advance(first + i * DUR_MS + MINUTE)
        ex.clock = data.now_ms()
        ex.set_price(data.price())
        actions.append(bot.run())
        pos = journal.position()
        stops = ex.open_stops()
        if pos and expects_stop:
            assert len(stops) == 1 and stops[0]["amount"] == pytest.approx(pos.amount)
        else:
            assert stops == []
    assert "BUY" in actions
    assert "BUY+SELL" not in actions and "BLOCKED" not in actions


def test_partial_position_accounting():
    from btclab.exchange import Fill

    j = Journal(":memory:")
    j.add_to_position(Fill(100, 1.0, 1.0, 100.0, 0.1, 1), 1.0, 90, "s1")
    j.add_to_position(Fill(200, 1.0, 1.0, 200.0, 0.2, 2), 1.0, 180, "s2")
    pos = j.position()
    assert pos.amount == 2.0 and pos.entry_cost == 300.0 and pos.entry_price == 150.0
    pnl1 = j.reduce_position(Fill(250, 1.0, 1.0, 250.0, 0.25, 3), "reduce", 3)
    assert pnl1 == pytest.approx(250 - 150)
    pnl2 = j.close_position(Fill(120, 1.0, 1.0, 120.0, 0.12, 4), "signal", 4)
    assert pnl2 == pytest.approx(120 - 150)
    assert j.position() is None
    assert j.realized_equity(1000) == pytest.approx(1000 + 100 - 30)
    assert float(j.get_state("target")) == 0.0
