"""Reads config.toml and the .env file."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
MODES = ("paper", "demo", "testnet", "live")


@dataclass(frozen=True)
class Settings:
    mode: str
    symbol: str
    timeframe: str
    live_money_confirmed: bool
    fast_ema: int
    slow_ema: int
    atr_period: int
    atr_multiplier: float
    starting_capital: float
    risk_per_trade: float
    max_position_fraction: float
    daily_loss_limit: float
    max_drawdown_limit: float
    fee_rate: float
    slippage: float
    stop_limit_buffer: float
    # Added later: they have defaults so older config.toml files keep working.
    capital_mode: str = "compound"
    amount_step: float = 0.00001
    min_notional: float = 5.0
    strategy: str = "ema_trend"
    breakout_levels: int = 3

    @property
    def base(self) -> str:
        """The asset being traded (BTC for BTC/USDT)."""
        return self.symbol.split("/")[0]

    @property
    def quote(self) -> str:
        """The asset used for payment (USDT for BTC/USDT)."""
        return self.symbol.split("/")[1]

    @property
    def database(self) -> Path:
        # One file per mode, so paper and testnet results never mix.
        return PROJECT / "data" / f"{self.mode}.db"


def load(path: str | Path | None = None, **overrides) -> Settings:
    path = Path(path) if path else PROJECT / "config.toml"
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    flat: dict = {}
    for section in raw.values():
        if isinstance(section, dict):
            flat.update(section)
    flat.update(overrides)
    try:
        s = Settings(**flat)
    except TypeError as e:
        raise ValueError(f"config.toml is invalid or incomplete: {e}") from e
    _validate(s)
    return s


def _validate(s: Settings) -> None:
    errors = []
    if s.mode not in MODES:
        errors.append(f"mode must be one of {MODES}")
    if s.timeframe != "4h":
        errors.append('timeframe must be "4h" (the strategies are written for 4-hour candles)')
    if "/" not in s.symbol:
        errors.append("symbol must look like 'BTC/USDT'")
    if not 1 < s.fast_ema < s.slow_ema:
        errors.append("fast_ema must be smaller than slow_ema")
    if not 0 < s.risk_per_trade <= 0.05:
        errors.append("risk_per_trade must be between 0 and 0.05 (5%)")
    if not 0 < s.max_position_fraction <= 1:
        errors.append("max_position_fraction must be between 0 and 1 (no leverage)")
    if s.atr_multiplier <= 0 or s.atr_period < 2:
        errors.append("atr_multiplier must be > 0 and atr_period >= 2")
    if s.starting_capital <= 0:
        errors.append("starting_capital must be positive")
    from .strategies import STRATEGIES

    if s.strategy not in STRATEGIES:
        errors.append(f"strategy must be one of: {', '.join(STRATEGIES)}")
    if s.breakout_levels not in (2, 3):
        errors.append("breakout_levels must be 2 or 3")
    if s.capital_mode not in ("compound", "fixed"):
        errors.append('capital_mode must be "compound" or "fixed"')
    if s.amount_step <= 0 or s.min_notional < 0:
        errors.append("amount_step must be positive and min_notional zero or positive")
    if s.mode == "live" and s.live_money_confirmed is not True:
        errors.append("live mode requires live_money_confirmed = true")
    if errors:
        raise ValueError("config.toml: " + "; ".join(errors))


def api_keys(mode: str) -> tuple[str, str]:
    """Reads API keys from environment variables first, then from the .env file."""
    env_file = PROJECT / ".env"
    values: dict[str, str] = {}
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip().strip('"').strip("'")
    prefix = {"testnet": "TESTNET", "demo": "DEMO"}.get(mode, "BINANCE")
    key = os.environ.get(f"{prefix}_API_KEY") or values.get(f"{prefix}_API_KEY", "")
    secret = os.environ.get(f"{prefix}_API_SECRET") or values.get(f"{prefix}_API_SECRET", "")
    if not key or not secret:
        raise ValueError(f"{prefix}_API_KEY and {prefix}_API_SECRET are empty in .env.")
    return key, secret
