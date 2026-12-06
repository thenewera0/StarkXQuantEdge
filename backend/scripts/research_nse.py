"""Which NSE (Indian market) strategies have a real edge? Measured on history, not waited for.

A strategy that has never traded cannot be judged, and waiting months for a paper bot to fire is
the slowest possible way to find out. This replays each candidate bar by bar over every bar Yahoo
serves (1h: ~2 years, 15m: ~58 days, 1d: ~12 years), with Indian costs, and applies the same
checks that caught every fake edge in this project:
  * net of costs (STT, exchange/SEBI/stamp/GST, slippage)
  * t-stat on non-overlapping trades (one open position per symbol)
  * first half vs second half (does the sign hold?)
  * breadth: share of symbols that were profitable (is it one lucky stock?)

Costs, round trip, as a fraction of notional (conservative retail, discount broker):
  intraday equity (MIS)    0.10%   STT 0.025% sell + charges ~0.01% + 2x 0.03% slippage
  delivery equity (CNC)    0.30%   STT 0.1% each side + stamp/charges ~0.03% + slippage
  index futures            0.06%   STT 0.02% sell + charges + 2x 0.015% slippage

CAVEAT: the 20 stocks are TODAY'S large caps (survivorship bias). It flatters long-only and
momentum results; anything that only barely passes should be treated as failing.

    python -m scripts.research_nse
"""
from __future__ import annotations

import concurrent.futures as cf
import warnings
from datetime import time as dtime

warnings.filterwarnings("ignore")

import numpy as np
import pandas as pd

from app import universe
from app.data.yahoo import fetch_klines
from app.lab.models import MarketContext
from app.lab.strategies.l11_nse_orb_pcr_15m import NSEOrbPcr15MStrategy
from app.lab.strategies.l12_nse_rs_vwap_1h import NSERSVwap1HStrategy
from app.lab.strategies.l13_nse_bank_nifty_statarb_1h import NSEBankNiftyStatArb1HStrategy
from app.market_hours import to_ist

COST_MIS, COST_CNC, COST_FUT = 0.0010, 0.0030, 0.0006
WINDOW = 300          # bars of context handed to a strategy (it only looks back ~100)


def stocks() -> list[str]:
    seen, out = set(), []
    for r in universe.catalog(["nse_eq"], allocatable_only=True):
        ps = r["provider_symbol"]
        if ps not in seen:
            seen.add(ps)
            out.append(ps)
    return out


def load(symbols: list[str], interval: str, n: int) -> dict[str, pd.DataFrame]:
    def one(s):
        try:
            return s, fetch_klines(s, interval, n)
        except Exception:
            return s, None
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        return {s: d for s, d in ex.map(one, symbols) if d is not None and len(d) > 50}


# --------------------------------------------------------------------------- simulators

def replay_lab(strategy, df: pd.DataFrame, cost: float, extra_fn=None, warm: int = 120,
               squareoff: dtime | None = None) -> list[dict]:
    """Bar-by-bar replay of a Lab strategy. One position at a time. Stop checked before target
    (pessimistic). Enters at the signal bar's close; exits on stop/target/max-hold/square-off."""
    trades, i, n = [], warm, len(df)
    while i < n - 1:
        ctx_bars = df.iloc[max(0, i - WINDOW + 1): i + 1]
        extra = extra_fn(ctx_bars) if extra_fn else {}
        ctx = MarketContext(symbol="x", timeframe=strategy.timeframe, bars=ctx_bars,
                            as_of=ctx_bars.index[-1].to_pydatetime(), extra_data=extra)
        sigs = strategy.on_bar_close(ctx)
        if not sigs:
            i += 1
            continue
        s = sigs[0]
        long = s.direction == "long"
        entry, stop, target = s.meta["entry"], s.meta["stop"], s.meta["target"]
        risk = abs(entry - stop)
        if risk <= 0:
            i += 1
            continue
        exit_px, j = None, i
        for j in range(i + 1, min(n, i + 1 + s.max_hold_bars)):
            hi, lo, cl = df["high"].iloc[j], df["low"].iloc[j], df["close"].iloc[j]
            if (lo <= stop) if long else (hi >= stop):
                exit_px = stop
                break
            if (hi >= target) if long else (lo <= target):
                exit_px = target
                break
            if squareoff is not None and to_ist(df.index[j].to_pydatetime()).time() >= squareoff:
                exit_px = cl
                break
            # never carry an intraday position across sessions
            if squareoff is not None and df.index[j].date() != df.index[i].date():
                exit_px = df["open"].iloc[j]
                break
        if exit_px is None:
            exit_px = df["close"].iloc[j]
        gross = (exit_px - entry) / entry if long else (entry - exit_px) / entry
        net = gross - cost
        trades.append({"t": df.index[i], "dir": s.direction, "net": net,
                       "r": net / (risk / entry)})
        i = j + 1
    return trades


def rsi(close: pd.Series, n: int) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def rsi2_pullback(df: pd.DataFrame, cost: float = COST_CNC) -> list[dict]:
    """Connors-style: long when close > SMA200 and RSI(2) < 10; exit at first close > SMA5, or
    after 10 days. Decision on close i, executed at close i (end-of-day order)."""
    c = df["close"]
    sma200, sma5, r2 = c.rolling(200).mean(), c.rolling(5).mean(), rsi(c, 2)
    trades, i, n = [], 200, len(df)
    while i < n - 1:
        if c.iloc[i] > sma200.iloc[i] and r2.iloc[i] < 10:
            entry = c.iloc[i]
            j = i + 1
            while j < n - 1 and j - i < 10 and c.iloc[j] <= sma5.iloc[j]:
                j += 1
            net = c.iloc[j] / entry - 1 - cost
            trades.append({"t": df.index[i], "dir": "long", "net": net, "r": np.nan})
            i = j + 1
        else:
            i += 1
    return trades


# --------------------------------------------------------------------------- reporting

def report(name: str, by_sym: dict[str, list[dict]]) -> dict:
    rows = [dict(t, sym=s) for s, ts in by_sym.items() for t in ts]
    if not rows:
        print(f"\n{name}: 0 trades")
        return {"name": name, "n": 0}
    d = pd.DataFrame(rows).sort_values("t")
    m, sd, n = d.net.mean(), d.net.std(ddof=1), len(d)
    t = m / (sd / np.sqrt(n)) if n > 1 and sd > 0 else 0.0
    h = n // 2
    sym_mean = d.groupby("sym").net.mean()
    years = max((d.t.iloc[-1] - d.t.iloc[0]).days / 365.25, 0.1)
    print(f"\n{name}")
    print(f"  trades {n} ({n / years:.0f}/yr) · hit {(d.net > 0).mean():.1%} · "
          f"net/trade {m * 100:+.3f}% · t={t:.2f}")
    print(f"  halves: {d.net.iloc[:h].mean() * 100:+.3f}% / {d.net.iloc[h:].mean() * 100:+.3f}%   "
          f"symbols profitable {int((sym_mean > 0).sum())}/{len(sym_mean)}")
    for k, g in d.groupby("dir"):
        print(f"  {k:5}: n={len(g)} net {g.net.mean() * 100:+.3f}%")
    return {"name": name, "n": n, "mean": m, "t": t,
            "halves": (d.net.iloc[:h].mean(), d.net.iloc[h:].mean()),
            "breadth": float((sym_mean > 0).mean())}


def main() -> None:
    eq = stocks()
    print(f"{len(eq)} NSE stocks + NIFTY / BANKNIFTY")
    results = []

    # ---- L12: relative strength pullback, 1h, vs NIFTY
    h1 = load(eq + ["^NSEI", "^NSEBANK"], "1h", 5000)
    nifty_h = h1.get("^NSEI")
    if nifty_h is not None:
        strat = NSERSVwap1HStrategy()
        def bench(ctx_bars):
            return {"benchmark_bars": nifty_h.loc[:ctx_bars.index[-1]].tail(WINDOW)}
        by = {}
        with cf.ThreadPoolExecutor(max_workers=8) as ex:
            futs = {ex.submit(replay_lab, strat, h1[s], COST_MIS * 1.5, bench): s
                    for s in eq if s in h1}
            for f, s in futs.items():
                by[s] = f.result()
        results.append(report("L12 RS pullback 1h (20 stocks vs NIFTY, swing, cost 0.15%)", by))

    # ---- L13: BankNifty vs Nifty spread, 1h
    bank = h1.get("^NSEBANK")
    if bank is not None and nifty_h is not None:
        strat = NSEBankNiftyStatArb1HStrategy()
        def pair(ctx_bars):
            return {"pair_bars": nifty_h.reindex(ctx_bars.index).ffill()}
        results.append(report("L13 BankNifty/Nifty spread 1h (index futures, cost 0.06%)",
                              {"BANKNIFTY": replay_lab(strat, bank, COST_FUT, pair)}))

    # ---- L11: opening-range breakout, 15m, PCR gate disabled (no free option-chain feed)
    m15 = load(eq, "15m", 3000)
    strat = NSEOrbPcr15MStrategy(params={"pcr_long_min": 0.0, "pcr_short_max": 99.0})
    by = {}
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(replay_lab, strat, m15[s], COST_MIS, None, 30, dtime(15, 15)): s
                for s in eq if s in m15}
        for f, s in futs.items():
            by[s] = f.result()
    results.append(report("L11 opening-range breakout 15m (20 stocks, intraday, ~58 days, cost 0.10%)", by))

    # ---- Daily classics, ~12 years
    d1 = load(eq + ["^NSEI"], "1d", 3000)
    by = {s: rsi2_pullback(d1[s]) for s in eq if s in d1}
    results.append(report("D1 RSI(2) pullback in uptrend, daily (20 stocks, delivery, cost 0.30%)", by))
    if "^NSEI" in d1:
        results.append(report("D1 RSI(2) pullback on NIFTY index (as a futures trade, cost 0.06%)",
                              {"NIFTY": rsi2_pullback(d1["^NSEI"], COST_FUT)}))

    print("\nVERDICT (needs t >= 2, same sign in both halves, >= 60% of symbols profitable):")
    for r in results:
        if not r.get("n"):
            print(f"  FAIL  {r['name']}: never traded")
            continue
        ok = r["t"] >= 2 and r["halves"][0] > 0 and r["halves"][1] > 0 and r["breadth"] >= 0.6
        print(f"  {'PASS' if ok else 'FAIL'}  {r['name']}: {r['mean'] * 100:+.3f}%/trade, t={r['t']:.2f}")


if __name__ == "__main__":
    main()
