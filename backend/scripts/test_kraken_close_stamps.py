"""Test: the Kraken fallback stamps bars at CLOSE, like Binance, so the live bar is dropped.

Before 2026-12-13 Kraken bars were stamped at their OPEN. During Binance rate-limit bans (most of
December) every consumer drops bars by "close stamp in the future", so Kraken's live, unfinished
bar slipped through: core, flash and the Lab traded on half-formed candles, and paper books were
marked on a 40-minute-old daily candle. Flash on those bars: 123 trades, -$386; on Binance bars:
17 trades, +$24. Offline: the HTTP call is faked.
"""

from __future__ import annotations

import sys
from pathlib import Path

backend_dir = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(backend_dir))

import pandas as pd

from app.data import kraken
from app.data.validate import validate_ohlcv


class _Resp:
    def __init__(self, payload):
        self._p = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._p


def main() -> int:
    fails = 0

    def check(name: str, ok: bool, detail: str = "") -> None:
        nonlocal fails
        print(f"  {'PASS' if ok else 'FAIL'}  {name} {detail}")
        fails += 0 if ok else 1

    now = pd.Timestamp.now(tz="UTC")
    live_open = now.floor("4h")                       # the bar that is still forming
    opens = [live_open - pd.Timedelta(hours=4 * k) for k in (3, 2, 1, 0)]
    rows = [[int(o.timestamp()), "1", "2", "0.5", "1.5", "1.2", "10", 5] for o in opens]
    orig = kraken.httpx.get
    kraken.httpx.get = lambda *a, **k: _Resp({"error": [], "result": {"XBTUSD": rows, "last": 0}})
    try:
        df = kraken.fetch_klines("BTCUSDT", "4h", 10)
    finally:
        kraken.httpx.get = orig

    last = df.index[-1]
    expect = live_open + pd.Timedelta(hours=4) - pd.Timedelta(milliseconds=1)
    check("Kraken bar stamped at close (open + 4h - 1ms)", last == expect, f"{last} vs {expect}")
    check("live bar's close stamp is in the future", last > now)
    clean, _ = validate_ohlcv(df, "4h")
    check("validate_ohlcv drops the unfinished Kraken bar", len(clean) == len(df) - 1
          and clean.index[-1] < now, f"{len(df)} -> {len(clean)}")

    print("SUCCESS" if not fails else f"FAILED ({fails})")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
