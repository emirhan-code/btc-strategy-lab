"""Strategy lab: races the candidates honestly against buy-and-hold, DCA and the original bot.

Method:
- The last 12 months are LOCKED: opened only once, deliberately, at the very end (--unlock).
- Before the lock, a walk-forward test: 2-year training, 6-month test, 6-month step.
  The training window is only used to pick a variant (the one with the higher Calmar ratio).
  Metrics come from the stitched curve of the test windows (periods the choice never saw).
- Cost stress test (2×, 3×), parameter plateau (all lengths ×0.75 / ×1.25), concentration,
  Deflated Sharpe Ratio with a persistent trial log, the 2022 bear market, block bootstrap.

Simplification: each variant runs once over the whole period, and the daily returns of the
variant chosen for each test window are stitched together. At a window boundary the position
state may differ between variants; this is a common, accepted approximation.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from statistics import NormalDist

import numpy as np
import pandas as pd

from .backtester import run
from .settings import PROJECT
from .strategies import DAY_MS, FAMILIES, create, to_daily

EULER = 0.5772156649
NORMAL = NormalDist()
BASELINE = "trend"
CANDIDATE_FAMILIES = ["trend_filter", "momentum", "breakout"]


# ------------------------------------------------------------------ basic calculations
def daily_value(equity: pd.DataFrame) -> pd.Series:
    day = equity["time"] // DAY_MS * DAY_MS
    v = equity.groupby(day)["strategy"].last()
    v.index = pd.to_datetime(v.index, unit="ms", utc=True)
    return v


def exposure(result) -> pd.Series:
    """Share of capital held in BTC at each 4h candle."""
    e = result.equity
    return pd.Series(e["exposure"].to_numpy(), index=pd.to_datetime(e["time"], unit="ms", utc=True))


def period(r: pd.Series, start, end) -> pd.Series:
    return r[(r.index >= start) & (r.index < end)]


def metrics(r: pd.Series) -> dict:
    """Summary metrics from daily returns (year = 365 days)."""
    if len(r) < 2:
        return {"cagr": None, "max_dd": None, "sharpe": None, "sortino": None, "calmar": None,
                "total": None, "days": len(r)}
    value = (1 + r).cumprod()
    peak = np.maximum.accumulate(np.concatenate([[1.0], value.to_numpy()]))[1:]
    max_dd = float((1 - value.to_numpy() / peak).max())
    years = len(r) / 365
    last = float(value.iloc[-1])
    cagr = last ** (1 / years) - 1 if last > 0 else -1.0
    std = float(r.std())
    downside = math.sqrt(float((np.minimum(r, 0) ** 2).mean()))
    return {
        "cagr": cagr,
        "max_dd": max_dd,
        "sharpe": float(r.mean()) / std * math.sqrt(365) if std > 0 else None,
        "sortino": float(r.mean()) / downside * math.sqrt(365) if downside > 0 else None,
        "calmar": cagr / max_dd if max_dd > 0 else None,
        "total": last - 1,
        "days": len(r),
    }


def make_windows(start: pd.Timestamp, end: pd.Timestamp, train_months=24, test_months=6, step_months=6) -> list:
    out, ts = [], start
    while True:
        train_end = ts + pd.DateOffset(months=train_months)
        test_end = train_end + pd.DateOffset(months=test_months)
        if test_end > end:
            break
        out.append((ts, train_end, train_end, test_end))
        ts = ts + pd.DateOffset(months=step_months)
    return out


def walk_forward(returns: dict[str, pd.Series], windows: list) -> tuple[pd.Series, list[str]]:
    pieces, chosen = [], []
    names = list(returns)
    for trs, tre, tes, tee in windows:
        best, best_value = names[0], -math.inf
        for name in names:
            c = metrics(period(returns[name], trs, tre))["calmar"]
            if c is not None and c > best_value:
                best, best_value = name, c
        chosen.append(best)
        pieces.append(period(returns[best], tes, tee))
    return pd.concat(pieces), chosen


def dca_returns(close: pd.Series, windows: list, fee: float, slippage: float) -> pd.Series:
    """Each test window starts in cash; BTC is bought every week with an equal amount."""
    pieces = []
    for _, _, tes, tee in windows:
        k = period(close, tes, tee)
        if k.empty:
            continue
        buys = max(1, math.ceil(len(k) / 7))
        cash, btc, values = 1.0, 0.0, []
        for j, p in enumerate(k.to_numpy()):
            if j % 7 == 0 and cash > 1e-12:
                amount = min(1 / buys, cash)
                btc += amount / (p * (1 + slippage)) * (1 - fee)
                cash -= amount
            values.append(cash + btc * p * (1 - fee))
        v = pd.Series([1.0] + values)
        pieces.append(pd.Series(v.pct_change().iloc[1:].to_numpy(), index=k.index))
    return pd.concat(pieces) if pieces else pd.Series(dtype=float)


def dsr(r: pd.Series, trial_srs: list[float]) -> dict:
    """Bailey & López de Prado: Sharpe probability deflated by the number of trials."""
    T = len(r)
    std = float(r.std())
    if T < 30 or std == 0:
        return {"dsr": None, "N": len(trial_srs), "sr_annual": None, "sr0_annual": None}
    sr = float(r.mean()) / std
    N = max(1, len(trial_srs))
    sr0 = 0.0
    if N > 1:
        V = float(np.var(trial_srs, ddof=1))
        if V > 0:
            sr0 = math.sqrt(V) * ((1 - EULER) * NORMAL.inv_cdf(1 - 1 / N)
                                  + EULER * NORMAL.inv_cdf(1 - 1 / (N * math.e)))
    g3 = float(r.skew())
    g4 = float(r.kurt()) + 3
    denom = math.sqrt(max(1e-12, 1 - g3 * sr + (g4 - 1) / 4 * sr ** 2))
    return {"dsr": NORMAL.cdf((sr - sr0) * math.sqrt(T - 1) / denom), "N": N,
            "sr_annual": sr * math.sqrt(365), "sr0_annual": sr0 * math.sqrt(365)}


def block_bootstrap(r: pd.Series, horizon: int, block: int = 15, n: int = 2000, seed: int = 7) -> dict | None:
    """Shuffles returns in blocks to create thousands of alternative histories."""
    x = r.to_numpy()
    size = len(x)
    if size < block * 3:
        return None
    rng = np.random.default_rng(seed)
    blocks = math.ceil(horizon / block)
    starts = rng.integers(0, size - block + 1, size=(n, blocks))
    idx = (starts[:, :, None] + np.arange(block)).reshape(n, -1)[:, :horizon]
    paths = np.cumprod(1 + x[idx], axis=1)
    peak = np.maximum.accumulate(np.concatenate([np.ones((n, 1)), paths], axis=1), axis=1)[:, 1:]
    ret = paths[:, -1] - 1
    dd = (1 - paths / peak).max(axis=1)
    q = lambda v, p: float(np.percentile(v, p))  # noqa: E731
    return {"horizon_days": horizon,
            "return_p5": q(ret, 5), "return_p50": q(ret, 50), "return_p95": q(ret, 95),
            "dd_p50": q(dd, 50), "dd_p95": q(dd, 95)}


def code_hash() -> str:
    h = hashlib.sha1()
    for name in ("strategies.py", "backtester.py"):
        h.update((Path(__file__).parent / name).read_bytes())
    return h.hexdigest()[:10]


# ------------------------------------------------------------------ trial log
class TrialLog:
    """Every strategy × variant × scale that is run counts as a trial; the N in the DSR comes from here."""

    COLUMNS = ["date", "code", "variant", "scale", "cost", "sr_daily", "days"]

    def __init__(self, path: Path):
        self.path = path
        if path.exists():
            # code is text: even if it is all digits like "2737631580" it must not become a number
            self.df = pd.read_csv(path, dtype={"code": str, "variant": str})
            self.df = self.df.drop_duplicates(["code", "variant", "scale", "cost"], keep="last")
        else:
            self.df = pd.DataFrame(columns=self.COLUMNS)

    def add(self, code: str, variant: str, scale: float, cost: float, r: pd.Series) -> None:
        std = float(r.std()) if len(r) > 1 else 0.0
        sr = float(r.mean()) / std if std > 0 else 0.0
        row = {"date": pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d %H:%M"), "code": str(code),
               "variant": variant, "scale": float(scale), "cost": float(cost),
               "sr_daily": sr, "days": len(r)}
        self.df = pd.concat([self.df, pd.DataFrame([row])], ignore_index=True)
        self.df = self.df.drop_duplicates(["code", "variant", "scale", "cost"], keep="last")

    def sharpe_list(self) -> list[float]:
        d = self.df[self.df["cost"].astype(float) == 1.0]
        return d["sr_daily"].astype(float).tolist()

    def save(self) -> None:
        self.path.parent.mkdir(exist_ok=True)
        self.df.to_csv(self.path, index=False)


# ------------------------------------------------------------------ main flow
def run_lab(raw4: pd.DataFrame, s, wf_start="2018-01-01", lock_months=12,
            train_months=24, test_months=6, step_months=6, unlock=False,
            out: Path | None = None) -> dict:
    out = out or PROJECT / "results"
    d4 = raw4.sort_values("time").drop_duplicates("time").reset_index(drop=True)
    dd = to_daily(d4)
    close = pd.Series(dd["close"].to_numpy(), index=pd.to_datetime(dd["time"], unit="ms", utc=True))
    calendar = close.index
    data_end = calendar[-1] + pd.Timedelta(days=1)
    lock_start = (data_end - pd.DateOffset(months=lock_months)).normalize()
    wf_begin = max(pd.Timestamp(wf_start, tz="UTC"), calendar[0])
    windows = make_windows(wf_begin, lock_start, train_months, test_months, step_months)
    if not windows:
        raise ValueError("Not enough data for walk-forward: at least one train+test window is needed before the lock")
    oos_start, oos_end = windows[0][2], windows[-1][3]

    code = code_hash()
    log = TrialLog(out / "trial_log.csv")
    variants = [v for vs in FAMILIES.values() for v in vs]

    # 1) Run every variant once over all the data at 1×, 2× and 3× costs
    returns: dict[float, dict[str, pd.Series]] = {1.0: {}, 2.0: {}, 3.0: {}}
    results: dict[str, object] = {}
    for mc in returns:
        for v in variants:
            res = run(d4, s, create(v, s), cost_multiplier=mc)
            r = daily_value(res.equity).pct_change().reindex(calendar).fillna(0.0)
            returns[mc][v] = r
            if mc == 1.0:
                results[v] = res
            log.add(code, v, 1.0, mc, period(r, oos_start, oos_end))

    # 2) Walk-forward (per family) + benchmarks
    bh = close.pct_change().fillna(0.0)
    bh_oos = pd.concat([period(bh, tes, tee) for _, _, tes, tee in windows])
    dca_oos = dca_returns(close, windows, s.fee_rate, s.slippage)
    oos, selections, stress = {}, {}, {}
    for family, members in FAMILIES.items():
        oos[family], selections[family] = walk_forward({v: returns[1.0][v] for v in members}, windows)
        stress[family] = {mc: metrics(walk_forward({v: returns[mc][v] for v in members}, windows)[0])
                          for mc in (2.0, 3.0)}

    # 3) Parameter plateau: the most often chosen variant, all lengths ×0.75 and ×1.25
    plateau = {}
    for family in FAMILIES:
        v = max(set(selections[family]), key=selections[family].count)
        base = metrics(period(returns[1.0][v], oos_start, oos_end))["sharpe"]
        neighbours = {}
        for scale in (0.75, 1.25):
            res = run(d4, s, create(v, s, scale))
            r = daily_value(res.equity).pct_change().reindex(calendar).fillna(0.0)
            log.add(code, v, scale, 1.0, period(r, oos_start, oos_end))
            neighbours[scale] = metrics(period(r, oos_start, oos_end))["sharpe"]
        passed = (base is not None and base > 0 and
                  all(x is not None and x > 0 and x >= 0.7 * base for x in neighbours.values()))
        plateau[family] = {"variant": v, "base": base, "x0.75": neighbours[0.75], "x1.25": neighbours[1.25],
                           "passed": passed}

    log.save()
    trial_srs = log.sharpe_list()

    # 4) Metrics
    m = {"buy_hold": metrics(bh_oos), "dca": metrics(dca_oos)}
    for family in FAMILIES:
        m[family] = metrics(oos[family])
        m[family]["trades"] = int(sum(
            ((results[v].trades["side"] == "SELL") &
             (pd.to_datetime(results[v].trades["time"], unit="ms", utc=True).between(tes, tee, inclusive="left"))).sum()
            for v, (_, _, tes, tee) in zip(selections[family], windows)))
        shares = [period(exposure(results[v]), tes, tee) for v, (_, _, tes, tee) in zip(selections[family], windows)]
        shares = [p for p in shares if len(p)]
        m[family]["exposure"] = float(pd.concat(shares).mean()) if shares else 0.0

    y22 = (pd.Timestamp("2022-01-01", tz="UTC"), pd.Timestamp("2023-01-01", tz="UTC"))
    bh22 = metrics(period(bh_oos, *y22))["total"]
    bands = {family: {"90": block_bootstrap(oos[family], 90), "365": block_bootstrap(oos[family], 365)}
             for family in FAMILIES}

    lock = None
    if unlock:
        lock = {"start": str(lock_start.date()), "end": str(data_end.date()),
                "buy_hold": metrics(period(bh, lock_start, data_end)), "families": {}}
        last_train = (lock_start - pd.DateOffset(months=train_months), lock_start)
        for family, members in FAMILIES.items():
            v = max(members, key=lambda x: metrics(period(returns[1.0][x], *last_train))["calmar"] or -math.inf)
            lock["families"][family] = {"variant": v, **metrics(period(returns[1.0][v], lock_start, data_end))}

    cards = {}
    for family in FAMILIES:
        cards[family] = scorecard(family, m, stress, plateau, oos, results, selections, windows,
                                  trial_srs, bh22, oos_start, oos_end, bands, lock, s)

    passing = [x for x in CANDIDATE_FAMILIES if cards[x]["verdict"] in ("PASSED", "PASSED PRE-SCREEN")]
    if passing:
        winner = max(passing, key=lambda x: m[x]["calmar"] or -math.inf)
        recommendation = (f"{winner} ({', '.join(sorted(set(selections[winner])))}) passed every check "
                          "and has the highest Calmar ratio."
                          + ("" if unlock else " Last step: open the locked 12 months once (--unlock)."))
    else:
        recommendation = ("No candidate passed every check. Honest conclusion: keep the original bot "
                          "(ema_trend) or go back to DCA / buy-and-hold. That is a valid and useful finding too.")

    report = {
        "date": pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d %H:%M UTC"),
        "code": code,
        "data": {"start": str(calendar[0].date()), "end": str(calendar[-1].date())},
        "lock": {"start": str(lock_start.date()), "opened": bool(unlock)},
        "walk_forward": {"train_months": train_months, "test_months": test_months, "step_months": step_months,
                         "n_windows": len(windows), "oos_start": str(oos_start.date()), "oos_end": str(oos_end.date()),
                         "windows": [[str(x.date()) for x in w] for w in windows]},
        "selections": selections,
        "metrics": m,
        "stress": {k: {str(mc): v for mc, v in d.items()} for k, d in stress.items()},
        "plateau": plateau,
        "n_trials": len(trial_srs),
        "expected_best_sharpe_by_luck": dsr(bh_oos, trial_srs)["sr0_annual"],
        "bootstrap": bands,
        "locked_period": lock,
        "scorecards": cards,
        "recommendation": recommendation,
        "risk_guard_warning": {
            family: (m[family]["max_dd"] or 0) > s.max_drawdown_limit for family in FAMILIES},
        "max_drawdown_limit": s.max_drawdown_limit,
    }
    out.mkdir(exist_ok=True)
    curves = pd.DataFrame({"buy_hold": (1 + bh_oos).cumprod(), "dca": (1 + dca_oos).cumprod(),
                           **{family: (1 + oos[family]).cumprod() for family in FAMILIES}})
    curves.index = curves.index.strftime("%Y-%m-%d")
    curves.rename_axis("date").to_csv(out / "lab_curves.csv")
    (out / "lab_summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str),
                                          encoding="utf-8")
    return report


def scorecard(family, m, stress, plateau, oos, results, selections, windows, trial_srs, bh22,
              oos_start, oos_end, bands, lock, s) -> dict:
    c = m[family]
    is_baseline = family == BASELINE
    rows = []

    def add(no, name, passed, detail):
        rows.append({"no": no, "criterion": name, "passed": passed, "detail": detail})

    def f(x, pct=False):
        if x is None:
            return "—"
        return f"{x * 100:.1f}%" if pct else f"{x:.2f}"

    # 1 Return per unit of risk
    refs = ["buy_hold", "dca"] + ([] if is_baseline else [BASELINE])
    sh_ok = c["sharpe"] is not None and all(m[k]["sharpe"] is None or c["sharpe"] >= m[k]["sharpe"] for k in refs)
    ca_ok = c["calmar"] is not None and all(m[k]["calmar"] is None or c["calmar"] >= m[k]["calmar"] for k in refs)
    add(1, "Return per unit of risk", sh_ok and ca_ok,
        f"Sharpe {f(c['sharpe'])}, Calmar {f(c['calmar'])} | " +
        ", ".join(f"{k}: {f(m[k]['sharpe'])}/{f(m[k]['calmar'])}" for k in refs))
    # 2 Drawdown
    bh_dd = m["buy_hold"]["max_dd"]
    add(2, "Drawdown", c["max_dd"] is not None and bh_dd is not None and c["max_dd"] <= 0.6 * bh_dd,
        f"{f(c['max_dd'], True)} (limit: buy & hold {f(bh_dd, True)} × 0.6 = {f((bh_dd or 0) * 0.6, True)})")
    # 3 Robust to costs
    s2, s3 = stress[family][2.0]["sharpe"], stress[family][3.0]["sharpe"]
    add(3, "Robust to costs", s2 is not None and m["buy_hold"]["sharpe"] is not None and s2 >= m["buy_hold"]["sharpe"],
        f"2× cost Sharpe {f(s2)}, 3× {f(s3)} (buy & hold {f(m['buy_hold']['sharpe'])})")
    # 4 Plateau
    p = plateau[family]
    add(4, "Parameter plateau", p["passed"],
        f"{p['variant']}: base {f(p['base'])}, ×0.75 {f(p['x0.75'])}, ×1.25 {f(p['x1.25'])} (must keep at least 70%)")
    # 5 Concentration
    sells = []
    for v, (_, _, tes, tee) in zip(selections[family], windows):
        tr = results[v].trades
        t = pd.to_datetime(tr["time"], unit="ms", utc=True)
        sells.append(tr[(tr["side"] == "SELL") & (t >= tes) & (t < tee)]["pnl"])
    pnls = pd.concat(sells) if sells else pd.Series(dtype=float)
    net = float(pnls.sum()) if len(pnls) else 0.0
    best_trade = float(pnls.max()) / net if net > 0 and len(pnls) else None
    window_returns = [metrics(period(oos[family], tes, tee))["total"] or 0.0 for _, _, tes, tee in windows]
    window_total = sum(window_returns)
    best_window = max(window_returns) / window_total if window_total > 0 else None
    if net <= 0 or window_total <= 0:
        detail = "no net profit, concentration cannot be measured"
    else:
        detail = (f"best trade / net profit = {f(best_trade, True)}, best 6 months / total = "
                  f"{f(best_window, True)} (both at most 50%)")
    add(5, "Concentration", best_trade is not None and best_window is not None
        and best_trade <= 0.5 and best_window <= 0.5, detail)
    # 6 DSR
    d = dsr(oos[family], trial_srs)
    add(6, "Selection correction (DSR)", d["dsr"] is not None and d["dsr"] >= 0.95,
        f"DSR {f(d['dsr'])} (at least 0.95), number of trials N={d['N']}, "
        f"best Sharpe expected by luck {f(d['sr0_annual'])}")
    # 7 Regime 2022
    y22 = (pd.Timestamp("2022-01-01", tz="UTC"), pd.Timestamp("2023-01-01", tz="UTC"))
    a22 = metrics(period(oos[family], *y22))["total"]
    if bh22 is None or a22 is None or bh22 >= 0:
        add(7, "Regime (2022 bear market)", None, "2022 is not in the test period of this data, or not a down year")
    else:
        add(7, "Regime (2022 bear market)", a22 >= bh22 / 2,
            f"2022: candidate {f(a22, True)}, buy & hold {f(bh22, True)} (at most half the loss)")
    # 8 Locked period
    if lock is None:
        add(8, "Locked 12 months", None, "Lock not opened (once, at the very end, with --unlock)")
    else:
        k, band = lock["families"][family], bands[family]["365"]
        ok = (band is not None and k["total"] is not None and
              band["return_p5"] <= k["total"] <= band["return_p95"] and
              (k["max_dd"] or 0) <= (lock["buy_hold"]["max_dd"] or 0))
        add(8, "Locked 12 months", ok,
            f"return {f(k['total'], True)} (expected band {f(band and band['return_p5'], True)} – "
            f"{f(band and band['return_p95'], True)}), drawdown {f(k['max_dd'], True)} "
            f"(buy & hold {f(lock['buy_hold']['max_dd'], True)})")

    required = [r for r in rows if r["passed"] is not None]
    if any(r["passed"] is False for r in required):
        verdict = "FAILED"
    elif lock is None:
        verdict = "PASSED PRE-SCREEN"
    else:
        verdict = "PASSED"
    if is_baseline:
        verdict = "BASELINE (" + verdict.lower() + ")"
    return {"verdict": verdict, "rows": rows}


def report_text(r: dict) -> str:
    def f(x, pct=False):
        if x is None:
            return "—"
        return f"{x * 100:+.1f}%" if pct else f"{x:.2f}"

    wf = r["walk_forward"]
    out = [
        f"Data: {r['data']['start']} -> {r['data']['end']}   Locked period: after {r['lock']['start']} "
        f"({'OPENED' if r['lock']['opened'] else 'closed'})",
        f"Walk-forward: {wf['n_windows']} windows ({wf['train_months']} months train / {wf['test_months']} months test), "
        f"unseen period {wf['oos_start']} -> {wf['oos_end']}",
        "",
        f"{'':14}{'CAGR':>9}{'Max DD':>10}{'Sharpe':>8}{'Calmar':>8}{'Avg BTC':>9}{'Sells':>7}",
    ]
    for name in ["buy_hold", "dca", BASELINE, *CANDIDATE_FAMILIES]:
        m = r["metrics"][name]
        exp = f"{m['exposure'] * 100:.0f}%" if "exposure" in m else "—"
        out.append(f"{name:14}{f(m['cagr'], True):>9}{f(-(m['max_dd'] or 0), True):>10}{f(m['sharpe']):>8}"
                   f"{f(m['calmar']):>8}{exp:>9}{m.get('trades', '—')!s:>7}")
    out.append("(Avg BTC: average share of capital held in BTC. All figures are from unseen test periods.)")
    out += ["", f"Trials in the trial log: {r['n_trials']} "
                f"(best Sharpe expected by pure luck, with no real edge ≈ {f(r['expected_best_sharpe_by_luck'])})"]
    for family in [*CANDIDATE_FAMILIES, BASELINE]:
        t = r["scorecards"][family]
        chosen = ", ".join(f"{v}×{r['selections'][family].count(v)}" for v in sorted(set(r["selections"][family])))
        out += ["", f"== {family}: {t['verdict']}   (chosen variants: {chosen})"]
        for row in t["rows"]:
            mark = {True: "✓", False: "✗", None: "·"}[row["passed"]]
            out.append(f"  {mark} {row['no']}. {row['criterion']}: {row['detail']}")
    warn = [k for k, v in r["risk_guard_warning"].items() if v]
    if warn:
        out += ["", f"Note: for {', '.join(warn)} the largest drawdown in the unseen period is bigger than "
                    f"max_drawdown_limit in the config ({r['max_drawdown_limit'] * 100:.0f}%). If you run a trial "
                    "with this strategy, adjust the limit; otherwise the bot stops buying during a normal drawdown."]
    out += ["", "RESULT: " + r["recommendation"],
            "This is an educational tool; a strategy that did well in the past can lose money in the future. "
            "Not financial advice."]
    return "\n".join(out)
