"""Robustness of the RSI(2) index pullback found by research_nse (NIFTY: +0.30%/trade, t=2.07).

Checks that killed every fake edge here: parameter neighbours (plateau or spike?), instruments it
was never tuned on (BANKNIFTY, SENSEX, NIFTY IT, then non-Indian indices), and a no-filter control.
Index-futures cost 0.06% round trip.

    python -m scripts.research_index_rsi2
"""
from __future__ import annotations

import warnings

warnings.filterwarnings("ignore")

import numpy as np
import pandas as pd

from app.data.yahoo import fetch_klines
from scripts.research_nse import rsi

COST = 0.0006


def run(df, entry_rsi=10, exit_sma=5, trend=200, max_hold=10, cost=COST):
    c = df["close"]
    tr = c.rolling(trend).mean() if trend else pd.Series(-np.inf, index=c.index)
    ex, r2 = c.rolling(exit_sma).mean(), rsi(c, 2)
    out, i, n = [], max(trend or 0, 20), len(c)
    while i < n - 1:
        if c.iloc[i] > tr.iloc[i] and r2.iloc[i] < entry_rsi:
            j = i + 1
            while j < n - 1 and j - i < max_hold and c.iloc[j] <= ex.iloc[j]:
                j += 1
            out.append(c.iloc[j] / c.iloc[i] - 1 - cost)
            i = j + 1
        else:
            i += 1
    a = np.array(out)
    if len(a) < 5:
        return len(a), np.nan, np.nan
    return len(a), a.mean(), a.mean() / (a.std(ddof=1) / np.sqrt(len(a)))


def main():
    syms = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK", "SENSEX": "^BSESN", "NIFTYIT": "^CNXIT",
            "SPX": "^GSPC", "NDX": "^NDX", "DAX": "^GDAXI", "FTSE": "^FTSE", "N225": "^N225"}
    data = {}
    for k, s in syms.items():
        try:
            data[k] = fetch_klines(s, "1d", 3000)
        except Exception as e:
            print("skip", k, e)
    nifty = data["NIFTY"]
    print(f"NIFTY {nifty.index[0].date()} -> {nifty.index[-1].date()}")
    print("\n1) parameter neighbours on NIFTY (n, net/trade, t):")
    for e in (5, 10, 15, 20, 25):
        cells = []
        for x in (3, 5, 10):
            n, m, t = run(nifty, entry_rsi=e, exit_sma=x)
            cells.append(f"exit SMA{x}: n={n:3} {m*100:+.2f}% t={t:4.1f}")
        print(f"  RSI2<{e:2}  " + "   ".join(cells))
    n, m, t = run(nifty, trend=0)
    print(f"  control, no 200d trend filter: n={n} {m*100:+.2f}% t={t:.1f}")
    n, m, t = run(nifty, trend=100)
    print(f"  100d trend filter instead:     n={n} {m*100:+.2f}% t={t:.1f}")
    print("\n2) same rule (RSI2<10, exit SMA5, 200d filter) on instruments it was never tuned on:")
    for k, df in data.items():
        n, m, t = run(df)
        yrs = (df.index[-1] - df.index[0]).days / 365.25
        print(f"  {k:10} {df.index[0].date()}  n={n:3} ({n/yrs:4.1f}/yr) net {m*100:+.3f}%  t={t:4.2f}")
    print("\n3) NIFTY by period:")
    c = nifty
    for a, b in (("2014", "2017"), ("2018", "2020"), ("2021", "2023"), ("2024", "2026")):
        sub = c[(c.index.year >= int(a)) & (c.index.year <= int(b))]
        # include 200 bars of warmup before the period
        start = max(0, c.index.get_loc(sub.index[0]) - 220)
        n, m, t = run(c.iloc[start: c.index.get_loc(sub.index[-1]) + 1])
        print(f"  {a}-{b}: n={n} net {m*100:+.3f}% t={t:.2f}")


if __name__ == "__main__":
    main()
