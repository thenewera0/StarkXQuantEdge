"""NSE index RSI(2) pullback: the one Indian-market strategy that survived testing.

Measured 2026-12-06 (`python -m scripts.research_nse`, `python -m scripts.research_index_rsi2`),
12 years of daily bars, index-futures cost 0.06% round trip:

  NIFTY: +0.30%/trade, t=2.07, 99 trades (~8/yr), positive in 2014-17, 18-20, 21-23 and 24-26.
  Same rule, never tuned on: SENSEX +0.27%, SPX +0.39% (t=2.75), NDX +0.46%, N225 +0.54%;
  BANKNIFTY +0.09%, NIFTY IT +0.09%, DAX +0.07%, FTSE -0.03%. 8 of 9 indices positive.
  Without the 200-day trend filter: +0.01%, so the filter is the edge, not the dip.

What FAILED on the same data (do not wire these in without new evidence):
  opening-range breakout 15m -0.06%, relative-strength pullback 1h -0.04%,
  BankNifty/Nifty spread +0.09% (t=0.67), RSI(2) on single stocks +0.01% after delivery STT.

Rule (pre-registered, not tuned further):
  enter at the close when close > SMA200 and RSI(2) < 10        (long only)
  exit at the first close above SMA5, or after 10 sessions
It trades rarely (~8 times a year per index) and holds for a few days. Rarely is the honest
frequency of this edge; firing more often means lowering the bar, and the neighbour test shows
the edge fading as the entry threshold loosens (RSI<25: +0.06%).

Practical instrument for an Indian account: NIFTY futures, or the NIFTYBEES ETF (ETF delivery STT
is 0.001%, so costs stay near the futures level).
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

# NIFTY is the primary (where it was found). The rest run as forward out-of-sample controls.
INDICES = {"NIFTY": "^NSEI", "SENSEX": "^BSESN", "BANKNIFTY": "^NSEBANK", "NIFTYIT": "^CNXIT"}
ENTRY_RSI, EXIT_SMA, TREND_SMA, MAX_HOLD = 10.0, 5, 200, 10
COST = 0.0006
NOTIONAL = 100_000.0     # paper notional per trade, in rupees
IST = timezone(timedelta(hours=5, minutes=30))

_DDL = """
CREATE TABLE IF NOT EXISTS nse_paper_trades (
    id          bigserial PRIMARY KEY,
    symbol      text NOT NULL,
    opened_day  date NOT NULL,
    entry       double precision NOT NULL,
    status      text NOT NULL DEFAULT 'open',
    closed_day  date,
    exit_px     double precision,
    sessions    integer,
    net_pct     double precision,
    reason      text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (symbol, opened_day)
)
"""

_cache: dict[str, tuple[float, object]] = {}
_lock = threading.Lock()


def rsi(close: pd.Series, n: int = 2) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def session_bars(symbol: str, bars: int = 400, now: datetime | None = None) -> pd.DataFrame:
    """Completed daily sessions, indexed by IST session date. Drops today's bar until 15:40 IST."""
    from .data.yahoo import fetch_klines
    df = fetch_klines(symbol, "1d", bars)[["open", "high", "low", "close"]].astype(float)
    # Yahoo daily bars are close-stamped one day after their open; the session date is the open.
    days = [(ts - pd.Timedelta(days=1)).tz_convert(IST).date() for ts in df.index]
    df.index = pd.Index(days, name="session")
    df = df[~df.index.duplicated(keep="last")]
    now_ist = (now or datetime.now(timezone.utc)).astimezone(IST)
    if len(df) and df.index[-1] >= now_ist.date() and now_ist.time() < datetime.strptime("15:40", "%H:%M").time():
        df = df.iloc[:-1]     # today's session is still trading: its "close" is not final
    return df


def state(df: pd.DataFrame) -> dict:
    """Indicator state at the last completed session."""
    c = df["close"]
    sma200, sma5, r2 = c.rolling(TREND_SMA).mean(), c.rolling(EXIT_SMA).mean(), rsi(c, 2)
    last = len(c) - 1
    return {"session": str(df.index[last]), "close": round(float(c.iloc[last]), 2),
            "sma200": round(float(sma200.iloc[last]), 2), "sma5": round(float(sma5.iloc[last]), 2),
            "rsi2": round(float(r2.iloc[last]), 1),
            "uptrend": bool(c.iloc[last] > sma200.iloc[last]),
            "entry_signal": bool(c.iloc[last] > sma200.iloc[last] and r2.iloc[last] < ENTRY_RSI)}


def backtest(df: pd.DataFrame) -> dict:
    c = df["close"]
    sma200, sma5, r2 = c.rolling(TREND_SMA).mean(), c.rolling(EXIT_SMA).mean(), rsi(c, 2)
    out, i, n = [], TREND_SMA, len(c)
    while i < n - 1:
        if c.iloc[i] > sma200.iloc[i] and r2.iloc[i] < ENTRY_RSI:
            j = i + 1
            while j < n - 1 and j - i < MAX_HOLD and c.iloc[j] <= sma5.iloc[j]:
                j += 1
            out.append(c.iloc[j] / c.iloc[i] - 1 - COST)
            i = j + 1
        else:
            i += 1
    a = np.array(out)
    yrs = max((pd.Timestamp(df.index[-1]) - pd.Timestamp(df.index[0])).days / 365.25, 0.1)
    if len(a) < 2:
        return {"trades": int(len(a))}
    return {"from": str(df.index[0]), "to": str(df.index[-1]), "trades": int(len(a)),
            "per_year": round(len(a) / yrs, 1), "hit_rate": round(float((a > 0).mean()), 3),
            "net_per_trade": round(float(a.mean()), 5),
            "t_stat": round(float(a.mean() / (a.std(ddof=1) / np.sqrt(len(a)))), 2)}


# --------------------------------------------------------------------------- paper ledger

def run_daily(now: datetime | None = None) -> dict:
    """Advance the paper ledger to the last completed NSE session. Idempotent."""
    from . import db
    if not db.enabled():
        return {"ok": False, "reason": "database not configured"}
    out: dict[str, object] = {}
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(_DDL)
        for name, sym in INDICES.items():
            try:
                df = session_bars(sym, 400, now)
            except Exception as exc:  # noqa: BLE001
                out[name] = f"data error: {exc}"
                continue
            if len(df) <= TREND_SMA + 5:
                out[name] = "not enough history"
                continue
            c = df["close"]
            sma200, sma5, r2 = c.rolling(TREND_SMA).mean(), c.rolling(EXIT_SMA).mean(), rsi(c, 2)
            day, px = df.index[-1], float(c.iloc[-1])
            cur.execute("SELECT id, opened_day, entry FROM nse_paper_trades "
                        "WHERE symbol=%s AND status='open' ORDER BY opened_day DESC LIMIT 1", (name,))
            row = cur.fetchone()
            if row:
                tid, opened, entry = row
                held = int((df.index > opened).sum())
                if held >= 1 and (px > float(sma5.iloc[-1]) or held >= MAX_HOLD):
                    net = px / float(entry) - 1 - COST
                    cur.execute("UPDATE nse_paper_trades SET status='closed', closed_day=%s, exit_px=%s, "
                                "sessions=%s, net_pct=%s, reason=%s WHERE id=%s",
                                (day, px, held, net,
                                 "close > SMA5" if px > float(sma5.iloc[-1]) else "10-session time stop", tid))
                    out[name] = f"closed {net * 100:+.2f}%"
                else:
                    out[name] = f"holding ({held} sessions)"
                continue
            if px > float(sma200.iloc[-1]) and float(r2.iloc[-1]) < ENTRY_RSI:
                cur.execute("INSERT INTO nse_paper_trades (symbol, opened_day, entry) VALUES (%s,%s,%s) "
                            "ON CONFLICT (symbol, opened_day) DO NOTHING", (name, day, px))
                out[name] = f"opened at {px:.2f}"
            else:
                why = "below 200-day average (downtrend)" if px <= float(sma200.iloc[-1]) else \
                      f"RSI(2) {float(r2.iloc[-1]):.0f} — needs < {ENTRY_RSI:.0f}"
                out[name] = f"no entry: {why}"
        conn.commit()
    return {"ok": True, **out}


def overview() -> dict:
    """Live state, the paper ledger, and the 12-year backtest (computed, cached 6h)."""
    from . import db

    def build():
        idx = {}
        for name, sym in INDICES.items():
            try:
                df = session_bars(sym, 3000)
                idx[name] = {"symbol": sym, "primary": name == "NIFTY", "state": state(df),
                             "backtest": backtest(df)}
            except Exception as exc:  # noqa: BLE001
                idx[name] = {"symbol": sym, "error": str(exc)}
        return idx

    now = time.time()
    with _lock:
        hit = _cache.get("idx")
        if not hit or now - hit[0] > 6 * 3600:
            _cache["idx"] = (now, build())
        indices = _cache["idx"][1]

    trades: list[dict] = []
    if db.enabled():
        try:
            with db.get_conn() as conn, conn.cursor() as cur:
                cur.execute(_DDL)
                conn.commit()
                cur.execute("SELECT symbol, opened_day, entry, status, closed_day, exit_px, sessions, "
                            "net_pct, reason FROM nse_paper_trades ORDER BY opened_day DESC LIMIT 200")
                cols = [c.name for c in cur.description]
                for r in cur.fetchall():
                    t = dict(zip(cols, r))
                    for k in ("opened_day", "closed_day"):
                        t[k] = str(t[k]) if t[k] else None
                    if t["net_pct"] is not None:
                        t["pnl_inr"] = round(t["net_pct"] * NOTIONAL, 2)
                    trades.append(t)
        except Exception as exc:  # noqa: BLE001
            logger.warning("nse paper ledger read failed: %s", exc)
    closed = [t for t in trades if t["status"] == "closed"]
    return {
        "strategy": "Index RSI(2) pullback in an uptrend (daily, long only)",
        "rules": [f"enter at the close when close > {TREND_SMA}-day average and RSI(2) < {ENTRY_RSI:.0f}",
                  f"exit at the first close above the {EXIT_SMA}-day average, or after {MAX_HOLD} sessions",
                  "cost 0.06% round trip (index futures / NIFTYBEES ETF)",
                  "NIFTY is primary; SENSEX, BANKNIFTY, NIFTY IT run as out-of-sample controls"],
        "indices": indices,
        "paper": {"notional_inr": NOTIONAL, "open": [t for t in trades if t["status"] == "open"],
                  "closed": closed, "closed_count": len(closed),
                  "net_pnl_inr": round(sum(t.get("pnl_inr", 0.0) for t in closed), 2)},
        "failed_tests": [
            "opening-range breakout 15m on 20 stocks: -0.06%/trade",
            "relative-strength pullback 1h on 20 stocks: -0.04%/trade",
            "BankNifty/Nifty spread 1h: +0.09%/trade, t=0.67 (noise)",
            "RSI(2) on single stocks: +0.01%/trade after delivery STT",
        ],
    }
