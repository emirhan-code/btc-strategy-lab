"""The lab (walk-forward, DSR, bootstrap) and the trial check tool."""
import json
import sqlite3

import numpy as np
import pandas as pd
import pytest
from helpers import DUR_MS, ROOT, generate, settings

from btclab import lab

MINUTE = 60_000
FAMILY_NAMES = ("trend", "trend_filter", "momentum", "breakout")


@pytest.fixture(scope="module")
def long_data():
    start = int(pd.Timestamp("2017-08-17", tz="UTC").timestamp() * 1000)
    return generate(16000, seed=11, start_price=4000, start_ms=start)


@pytest.fixture(scope="module")
def report(long_data, tmp_path_factory):
    out = tmp_path_factory.mktemp("lab")
    r = lab.run_lab(long_data, settings(), out=out)
    return r, out


def test_lab_outputs(report):
    r, out = report
    assert r["walk_forward"]["n_windows"] >= 5
    assert not r["lock"]["opened"]
    for family in FAMILY_NAMES:
        t = r["scorecards"][family]
        assert [row["no"] for row in t["rows"]] == list(range(1, 9))
        assert t["rows"][7]["passed"] is None  # item 8 is not evaluated before the lock is opened
        assert len(r["selections"][family]) == r["walk_forward"]["n_windows"]
    curves = pd.read_csv(out / "lab_curves.csv")
    assert {"buy_hold", "dca", *FAMILY_NAMES} <= set(curves.columns)
    json.loads((out / "lab_summary.json").read_text(encoding="utf-8"))
    print(lab.report_text(r))


def test_locked_period_does_not_change_test_results(long_data, report, tmp_path):
    """Opening the lock must not change the walk-forward (unseen period) results."""
    r, _ = report
    r2 = lab.run_lab(long_data, settings(), out=tmp_path, unlock=True)
    assert r2["metrics"] == r["metrics"]
    assert r2["scorecards"]["breakout"]["rows"][7]["passed"] is not None


def test_trial_count_does_not_grow_on_rerun(long_data, tmp_path):
    s = settings()
    n1 = lab.run_lab(long_data, s, out=tmp_path)["n_trials"]
    n2 = lab.run_lab(long_data, s, out=tmp_path)["n_trials"]
    assert n1 == n2 == 14  # 6 variants + 4 families × 2 plateau scales


def test_walk_forward_picks_the_one_good_in_training():
    days = pd.date_range("2020-01-01", periods=1000, freq="D", tz="UTC")
    rng = np.random.default_rng(0)
    good = pd.Series(rng.normal(0.002, 0.01, len(days)), index=days)
    bad = pd.Series(rng.normal(-0.002, 0.01, len(days)), index=days)
    windows = lab.make_windows(days[0], days[-1], 12, 3, 3)
    _, chosen = lab.walk_forward({"bad": bad, "good": good}, windows)
    assert set(chosen) == {"good"}


def test_dsr_logic():
    days = pd.date_range("2018-01-01", periods=2000, freq="D", tz="UTC")
    rng = np.random.default_rng(1)
    noise = pd.Series(rng.normal(0, 0.02, len(days)), index=days)
    strong = pd.Series(rng.normal(0.004, 0.02, len(days)), index=days)
    trials = list(rng.normal(0, 0.02, 50))  # 50 trials
    assert lab.dsr(noise, trials)["dsr"] < 0.5
    assert lab.dsr(strong, trials)["dsr"] > 0.95
    single = lab.dsr(strong, [0.1])  # no correction with a single trial
    assert single["sr0_annual"] == 0.0


def test_dca_covers_the_whole_window():
    days = pd.date_range("2020-01-01", periods=400, freq="D", tz="UTC")
    price = pd.Series(np.linspace(100, 200, len(days)), index=days)
    windows = lab.make_windows(days[0], days[-1] + pd.Timedelta(days=1), 6, 6, 6)
    r = lab.dca_returns(price, windows, 0.001, 0.0005)
    assert len(r) == sum(len(lab.period(price, tes, tee)) for _, _, tes, tee in windows)
    assert r.sum() > 0  # DCA wins in a rising market


def test_bootstrap_band():
    days = pd.date_range("2020-01-01", periods=800, freq="D", tz="UTC")
    r = pd.Series(np.random.default_rng(2).normal(0.001, 0.02, len(days)), index=days)
    b = lab.block_bootstrap(r, 90)
    assert b["return_p5"] < b["return_p50"] < b["return_p95"]
    assert 0 < b["dd_p50"] < b["dd_p95"] < 1


def test_trial_check_passes_a_clean_trial(tmp_path, long_data):
    from trial_check import check

    from bot import Bot
    from btclab.data import CsvData
    from btclab.exchange import PaperExchange
    from btclab.journal import Journal
    from btclab.risk import RiskGuard

    s = settings(strategy="ema_trend")
    start = int(pd.Timestamp("2022-03-01", tz="UTC").timestamp() * 1000)
    data = CsvData(long_data, "4h", start + MINUTE)
    journal = Journal(tmp_path / "trial.db")
    bot = Bot(s, data, PaperExchange(s, data), journal, RiskGuard(s, journal, tmp_path / "STOP"))
    rng = np.random.default_rng(3)
    for i in range(400):
        if rng.random() < 0.3:  # the computer is asleep
            continue
        data.advance(start + i * DUR_MS + MINUTE)
        bot.run()
    db = sqlite3.connect(tmp_path / "trial.db")
    rows, info = check(s, db, df=long_data, log_path=tmp_path / "none.log", lab_path=tmp_path / "none.json")
    statuses = {r["check"]: r["status"] for r in rows}
    assert "FAIL" not in statuses.values(), rows
    assert statuses["Signal match"] in ("PASS", "INFO")
    assert info["strategy"] == "ema_trend"


def test_trial_check_catches_a_position_without_stop(tmp_path, long_data):
    from trial_check import check

    from btclab.journal import Journal

    s = settings(strategy="ema_trend")
    j = Journal(tmp_path / "broken.db")
    t = int(pd.Timestamp("2022-03-01", tz="UTC").timestamp() * 1000)
    j.record_equity(t, 1000, 1)
    with j.db:
        j.db.execute("INSERT INTO decisions (time, candle_time, close, decision, note, strategy, position, has_stop) "
                     "VALUES (?, ?, 1, 'HOLD', 'x', 'ema_trend', 1, 0)", (t, t - DUR_MS))
    rows, _ = check(s, j.db, df=long_data, log_path=tmp_path / "none.log", lab_path=tmp_path / "none.json")
    assert {r["check"]: r["status"] for r in rows}["Operations"] == "FAIL"


def test_documented_files_exist():
    for name in ("bot.py", "backtest.py", "lab.py", "trial_check.py", "dashboard.py", "README.md"):
        assert (ROOT / name).exists()
