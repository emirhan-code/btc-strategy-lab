"""Risk guard: whatever the strategy says, no new trade is opened unless these rules pass."""
from __future__ import annotations

from pathlib import Path

from .settings import PROJECT


class RiskGuard:
    def __init__(self, s, journal, stop_file: Path | None = None):
        self.s = s
        self.journal = journal
        self.stop_file = stop_file or PROJECT / "STOP"

    def entry_allowed(self, equity: float, now_ms: int) -> tuple[bool, str]:
        s = self.s
        if self.stop_file.exists():
            return False, "STOP file exists, no new trades"

        # After --reset-peak, the peak is calculated from records after that moment.
        was_reset = self.journal.get_state("peak_reset") is not None
        floor = 0.0 if was_reset else s.starting_capital
        peak = max(self.journal.equity_peak() or 0.0, floor, equity)
        drawdown = 1 - equity / peak
        if drawdown >= s.max_drawdown_limit:
            return False, (
                f"{drawdown * 100:.1f}% below the peak (limit {s.max_drawdown_limit * 100:.0f}%). "
                "To review and continue: python bot.py --reset-peak"
            )

        day_start = self.journal.start_of_day_equity(now_ms)
        if day_start:
            daily = equity / day_start - 1
            if daily <= -s.daily_loss_limit:
                return False, f"Today's loss is {-daily * 100:.1f}%, daily limit reached"

        return True, "OK"
