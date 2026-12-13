"""Test: Lab variant stats are net of costs and measure a real max drawdown.

max_dd_pct used to be stored as 0.0 forever, so the governor's 15% drawdown pause could never fire
and the leaderboard showed 0% drawdown on a variant that had lost all four of its trades.
"""

from __future__ import annotations

import sys
from pathlib import Path

backend_dir = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(backend_dir))

from app.lab.engine import net_trade_stats


def _t(day: int, pnl: float, fee: float = 0.0) -> dict:
    return {"entry_time": f"2026-12-{day:02d}T00:00:00", "exit_time": f"2026-12-{day:02d}T04:00:00",
            "realized_pnl_usd": pnl, "fee_paid_usd": fee, "risk_r_usd": 50.0, "realized_r": pnl / 50.0}


def main() -> int:
    fails = 0

    def check(name: str, ok: bool, detail: str = "") -> None:
        nonlocal fails
        print(f"  {'PASS' if ok else 'FAIL'}  {name} {detail}")
        fails += 0 if ok else 1

    # +100, then -50 x 4 (with $1 fee each): peak 10,100 -> trough 9,896 = 2.02% drawdown
    trades = [_t(1, 100.0), _t(2, -50.0, 1.0), _t(3, -50.0, 1.0), _t(4, -50.0, 1.0), _t(5, -50.0, 1.0)]
    s = net_trade_stats(trades)
    check("max drawdown measured from the running peak", abs(s["max_dd_pct"] - 2.02) < 0.01, f"{s['max_dd_pct']}")
    check("P&L is net of costs", abs(s["realized_usd"] - (-104.0)) < 1e-9, f"{s['realized_usd']}")
    check("net R uses risk dollars", abs(trades[1]["realized_r"] - (-51.0 / 50.0)) < 1e-9)
    check("counts trades and days", s["n_trades"] == 5 and s["active_days"] == 5)
    allloss = net_trade_stats([_t(1, -50.0), _t(2, -50.0)])
    check("all-loss variant has non-zero drawdown and PF 0", allloss["max_dd_pct"] > 0 and allloss["profit_factor"] == 0.0)
    check("empty variant is flat", net_trade_stats([])["max_dd_pct"] == 0.0)

    print("SUCCESS" if not fails else f"FAILED ({fails})")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
