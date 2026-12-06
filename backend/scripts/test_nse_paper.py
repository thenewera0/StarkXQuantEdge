"""Invariants for app.nse_paper (NSE index RSI(2) pullback).

    python -m scripts.test_nse_paper
"""
from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import pandas as pd

from app import nse_paper as n
from app.lab.models import MarketContext
from app.lab.strategies import build_strategy

FAILS: list[str] = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


def main():
    # 1. a steady uptrend with one sharp 3-day dip must produce exactly one entry and a profit
    idx = pd.date_range("2024-01-01", periods=320, freq="D").date
    px = np.linspace(100, 160, 320)
    px[300:303] = px[299] * np.array([0.97, 0.95, 0.94])
    df = pd.DataFrame({"open": px, "high": px, "low": px, "close": px}, index=idx)
    bt = n.backtest(df)
    check("backtest: one dip -> one trade", bt.get("trades") == 1, str(bt))
    st = n.state(df.iloc[:303])
    check("state: dip in uptrend is an entry signal", st["entry_signal"] and st["uptrend"], str(st))

    # 2. the same dip below the 200-day average must NOT trade (the filter is the edge)
    down = df.copy()
    down["close"] = down["close"][::-1].values
    check("no entries in a downtrend", n.backtest(down).get("trades", 0) == 0)

    # 3. today's still-trading session is dropped before 15:40 IST, kept after
    stamps = pd.date_range("2026-12-01 03:45", periods=5, freq="D", tz="UTC") + pd.Timedelta(days=1)
    raw = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 0.0}, index=stamps)
    import app.data.yahoo as y
    orig = y.fetch_klines
    y.fetch_klines = lambda *a, **k: raw.copy()
    try:
        mid = n.session_bars("^NSEI", now=datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc))   # 11:30 IST
        after = n.session_bars("^NSEI", now=datetime(2026, 12, 5, 10, 30, tzinfo=timezone.utc))  # 16:00 IST
    finally:
        y.fetch_klines = orig
    check("session dates are the IST trading day", str(after.index[-1]) == "2026-12-05", str(after.index[-1]))
    check("forming session dropped intraday", str(mid.index[-1]) == "2026-12-04", str(mid.index[-1]))

    # 4. the NSE Lab strategies now build valid Signals (they raised TypeError before)
    rng = np.random.default_rng(1)
    t = pd.date_range("2026-10-01 04:00", periods=400, freq="h", tz="UTC")
    c = 100 * np.exp(np.cumsum(0.004 * rng.standard_normal(400)))
    bars = pd.DataFrame({"open": c, "high": c * 1.004, "low": c * 0.996, "close": c,
                         "volume": 1e5 * (1 + rng.random(400))}, index=t)
    for sid in ("nse_rs_vwap_1h", "nse_bank_nifty_statarb_1h"):
        strat = build_strategy(sid, f"{sid}_base", {})
        ok, err = True, ""
        for i in range(120, 400, 3):
            try:
                strat.on_bar_close(MarketContext(symbol="X", timeframe="1h", bars=bars.iloc[:i],
                                                 as_of=bars.index[i - 1].to_pydatetime(),
                                                 extra_data={"benchmark_bars": bars.iloc[:i] * 0.99,
                                                             "pair_bars": bars.iloc[:i] ** 0.9}))
            except Exception as exc:  # noqa: BLE001
                ok, err = False, repr(exc)
                break
        check(f"{sid}: on_bar_close never raises", ok, err)

    print(f"\n{'ALL PASS' if not FAILS else str(len(FAILS)) + ' FAILED: ' + ', '.join(FAILS)}")
    raise SystemExit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
