"""Cross-asset allocation books: the balanced basket, a trend hedge, and their 50/50 blend.

WHY THIS EXISTS (measured 2026-12-06, `python -m scripts.research_regime`)
The balanced rebalancing basket is the strongest edge measured in this project, but it is
long-only. It made +17.6% / +29.1% / +36.8% in 2023 / 2024 / 2025 and then LOST money in 2026,
when every class it holds fell together (crypto -42%, commodities -22%, indices -6% over 90 days).
A long-only book cannot earn when everything falls. That is not a bug to tune away; it is the
structure.

The standard answer is a second, structurally different leg: time-series trend following that is
allowed to go SHORT (managed-futures style; Moskowitz/Ooi/Pedersen 2012, Hurst/Ooi/Pedersen
"A Century of Evidence on Trend Following"). Nothing here was mined. The lookbacks are the
textbook 1/3/12-month ensemble, sizing is inverse volatility, every class gets an equal budget,
and gross exposure never exceeds 1.0 (no leverage).

What the walk-forward measurement says, honestly (2023-10 -> 2026-12, unbiased picks):
                 full window          last 365d       2026
    basket      +40.2%  dd -18.5%    -12.1%          -11.5%
    trend        +4.7%  dd -15.6%     +3.4%           +2.5%
    blend       +23.2%  dd  -9.6%     -4.0%           -4.1%
    half basket +19.6%  dd  -9.5%     -6.0%           -5.7%   (50% basket, 50% cash)
  * Trend is NOT a proven edge: Sharpe 0.23, negative at double costs, and negative without
    crypto. A first run looked far better (+21%) only because the picks had look-ahead (today's
    top-volume coins) — fixed by pinning CRYPTO_PINNED.
  * The blend is about as good as simply halving the basket (Sharpe 0.90 vs 0.90). The trend leg
    behaves like cash that earns a little in sell-offs. Its job is to cut exposure in a falling
    market; it does not add return. It is a PAPER experiment, and the forward ledger below is
    what will decide whether it earns its place.
  * Nothing here is profitable in the 2026 regime. The honest goal in this market is to lose
    less, and to have a clean forward record ready to compare the books.

Every number shown to the user is computed from the live panel by `backtest_table()`; nothing in
this file is a hard-coded result. The forward PAPER record (`run_daily`) starts empty and
accumulates real daily marks; it is never back-filled.
"""

from __future__ import annotations

import concurrent.futures as cf
import json
import logging
import threading
import time
from datetime import date

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

CLASSES = ("crypto", "forex", "commodities", "indices", "rates")
PER_CLASS = 6
# Six largest non-stablecoin cryptos by market cap in early 2023, when the backtest window opens.
# Ranking by TODAY'S volume (as the catalog does) would be look-ahead: a coin is often top-volume
# now precisely because it just rallied. Pinning the start-of-window leaders removes that bias.
CRYPTO_PINNED = ("BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "ADAUSDT", "DOGEUSDT")

LOOKBACKS = (21, 63, 252)     # 1, 3, 12 months — the literature's standard set, not optimised
VOL_WINDOW = 60
COST = 0.002                  # 20bp per unit of turnover (same as every other study here)
SHORT_FUNDING_DAILY = 0.10 / 365   # crypto shorts pay ~10%/yr funding (conservative)
START_EQUITY = 10_000.0
# Rebalance cadence in calendar days. Daily rebalancing was measured and DIES on costs (-0.4%);
# weekly / 10-day / monthly all work. Do not shorten these.
BOOKS = {"basket": 21, "trend": 7, "blend": 7}
BOOK_LABEL = {
    "basket": "Balanced basket (long only, monthly rebalance)",
    "trend": "Trend hedge (long/short, 1-3-12m, weekly) — experimental",
    "blend": "50/50 basket + trend hedge",
}

_lock = threading.Lock()
_cache: dict[str, tuple[float, object]] = {}
_TTL = 6 * 3600


# --------------------------------------------------------------------------- universe + data

def picks(per_class: int = PER_CLASS) -> list[dict]:
    """Deterministic, diversified picks: round-robin across each class's sub-groups.

    Taking the first N catalog names gave 5 precious metals (one a Micro-Gold duplicate of Gold)
    and 6 US equity indices — far less diversified than the RANDOM baskets the research measured.
    Rotating through the catalog's own groups (metals/energy/grains/softs/livestock; US/Europe/
    Asia/...) is a mechanical rule, not a hand-pick made with hindsight.
    """
    from . import universe as _u

    out: list[dict] = []
    for cat in CLASSES:
        if cat == "crypto":
            for sym in CRYPTO_PINNED[:per_class]:
                entry = _u.resolve(sym) or {"symbol": sym, "name": sym, "provider": "binance",
                                            "provider_symbol": sym}
                out.append({**entry, "category": "crypto"})
            continue
        rows = [r for r in _u.catalog([cat], allocatable_only=True)
                if "MICRO" not in r["symbol"].upper()]
        groups: dict[str, list[dict]] = {}
        for r in rows:
            groups.setdefault(r.get("group") or "", []).append(r)
        queues = list(groups.values())
        chosen: list[dict] = []
        while len(chosen) < per_class and any(queues):
            for q in queues:
                if q and len(chosen) < per_class:
                    chosen.append(q.pop(0))
        out.extend({**r, "category": cat} for r in chosen)
    return out


def _load_close(symbol: str, bars: int) -> pd.Series | None:
    from . import universe as _u
    try:
        df = _u.fetch(symbol, "1d", bars)
        close = df["close"].astype(float)
        idx = pd.to_datetime(close.index)
        idx = idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC")
        # Bars are stamped at their CLOSE. A stamp still in the future is today's unfinished bar:
        # its "close" is a live price. Marking a book on it labelled the first paper day 2026-12-07
        # while it was still 2026-12-06.
        done = idx <= pd.Timestamp.now(tz="UTC")
        close, idx = close[done], idx[done]
        close.index = idx.normalize()
        close = close[~close.index.duplicated(keep="last")].sort_index()
        return close if len(close) > max(LOOKBACKS) + VOL_WINDOW else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("allocation_books: %s history failed: %s", symbol, exc)
        return None


def load_panel(bars: int = 1400) -> tuple[pd.DataFrame, dict[str, str]]:
    """Aligned daily close panel (calendar days; tradfi forward-filled over weekends)."""
    entries = picks()
    cat_of = {e["symbol"]: e["category"] for e in entries}
    series: dict[str, pd.Series] = {}
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        for e, s in zip(entries, ex.map(lambda e: _load_close(e["symbol"], bars), entries)):
            if s is not None:
                series[e["symbol"]] = s
    if not series:
        return pd.DataFrame(), cat_of
    panel = pd.DataFrame(series).sort_index()
    panel = panel.asfreq("D").ffill(limit=5).dropna(how="any")
    return panel, {s: cat_of[s] for s in panel.columns}


# --------------------------------------------------------------------------- weights

def _class_budget(raw: pd.Series, cat_of: dict[str, str]) -> pd.Series:
    """Equal budget per class; inside a class weights follow |raw|; total gross <= 1."""
    out = pd.Series(0.0, index=raw.index)
    classes = sorted({cat_of[s] for s in raw.index})
    for c in classes:
        names = [s for s in raw.index if cat_of[s] == c]
        g = float(raw[names].abs().sum())
        if g > 1e-12:
            out[names] = raw[names] / g / len(classes)
    return out


def trend_score(panel: pd.DataFrame, i: int) -> pd.Series:
    """Average sign of the 1/3/12-month return, in [-1, 1]. Uses rows <= i only."""
    sc = pd.Series(0.0, index=panel.columns)
    for lb in LOOKBACKS:
        sc += np.sign(panel.iloc[i] / panel.iloc[i - lb] - 1.0)
    return sc / len(LOOKBACKS)


def _inv_vol(panel: pd.DataFrame, i: int) -> pd.Series:
    rets = panel.iloc[max(0, i - VOL_WINDOW): i + 1].pct_change().dropna()
    vol = (rets.std() * np.sqrt(365)).clip(lower=0.03).fillna(1.0)
    return 1.0 / vol


def weights(book: str, panel: pd.DataFrame, i: int, cat_of: dict[str, str]) -> pd.Series:
    """Target weights at the close of row i (no look-ahead). Positive long, negative short."""
    if book == "basket":
        return _class_budget(pd.Series(1.0, index=panel.columns), cat_of)
    if book == "trend":
        # Inverse-vol slot per name, scaled by signal strength. A mixed signal leaves part of the
        # slot in cash rather than handing it to another name.
        return _class_budget(_inv_vol(panel, i), cat_of) * trend_score(panel, i)
    if book == "blend":
        return 0.5 * weights("basket", panel, i, cat_of) + 0.5 * weights("trend", panel, i, cat_of)
    raise ValueError(f"unknown book {book!r}")


# --------------------------------------------------------------------------- backtest

def warmup() -> int:
    return max(LOOKBACKS) + 1


def backtest(book: str, panel: pd.DataFrame, cat_of: dict[str, str],
             cost: float = COST, funding: float = SHORT_FUNDING_DAILY) -> pd.Series:
    """Walk-forward equity curve. Weights set at close i earn from row i+1 onward."""
    rets = panel.pct_change().fillna(0.0)
    crypto = pd.Series([cat_of[s] == "crypto" for s in panel.columns], index=panel.columns)
    every = BOOKS[book]
    start = warmup()
    w = pd.Series(0.0, index=panel.columns)
    eq, curve = 1.0, []
    for i in range(start, len(panel)):
        if i > start:
            r = rets.iloc[i]
            port = float((w * r).sum())
            short_crypto = float(w[(w < 0) & crypto].abs().sum())
            eq *= 1.0 + port - funding * short_crypto
            w = w * (1.0 + r) / (1.0 + port) if abs(1.0 + port) > 1e-9 else w
        if (i - start) % every == 0:
            new = weights(book, panel, i, cat_of)
            eq *= 1.0 - cost * float((new - w).abs().sum())
            w = new
        curve.append(eq)
    return pd.Series(curve, index=panel.index[start:])


def _stats(s: pd.Series) -> dict:
    s = s / s.iloc[0]
    r = s.pct_change().dropna()
    sharpe = float(r.mean() / r.std() * np.sqrt(365)) if len(r) > 2 and r.std() > 0 else 0.0
    return {"return": round(float(s.iloc[-1] - 1.0), 4),
            "max_drawdown": round(float((s / s.cummax() - 1.0).min()), 4),
            "sharpe": round(sharpe, 2)}


def backtest_table(panel: pd.DataFrame, cat_of: dict[str, str]) -> dict:
    curves = {b: backtest(b, panel, cat_of) for b in BOOKS}
    n = len(next(iter(curves.values())))
    windows = [d for d in (90, 180, 365, 730) if d < n] + [n]
    table = {b: {str(d): _stats(c.iloc[-d:]) for d in windows} for b, c in curves.items()}
    years = {b: {str(y): round(float(g.iloc[-1] / g.iloc[0] - 1.0), 4)
                 for y, g in c.groupby(c.index.year) if len(g) > 20}
             for b, c in curves.items()}
    stressed = {b: _stats(backtest(b, panel, cat_of, cost=2 * COST, funding=2 * SHORT_FUNDING_DAILY))
                for b in BOOKS}
    dr = pd.DataFrame({b: c.pct_change() for b, c in curves.items()}).dropna()
    return {
        "from": str(curves["basket"].index[0].date()), "to": str(curves["basket"].index[-1].date()),
        "days": n, "windows": [str(d) for d in windows],
        "by_window": table, "by_year": years, "double_cost_full_window": stressed,
        "corr_basket_trend": round(float(dr["basket"].corr(dr["trend"])), 2),
        # When Binance bans the server IP, crypto history comes from Kraken (max 720 daily bars),
        # which shortens the common window. Say so rather than present a 1-year test as "full".
        "data_note": (None if n >= 700 else
                      f"Only {n} days of shared history were available from the server's data feeds "
                      "right now (Binance was rate-limiting); the 3-year test is in "
                      "scripts/research_regime.py."),
        "equity": {b: [{"date": str(ix.date()), "equity": round(float(v), 4)}
                       for ix, v in c.iloc[::7].items()] for b, c in curves.items()},
    }


# --------------------------------------------------------------------------- live model

def _cached(key: str, fn):
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < _TTL:
        return hit[1]
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < _TTL:
            return hit[1]
        val = fn()
        _cache[key] = (time.time(), val)
        return val


def _panel_cached() -> tuple[pd.DataFrame, dict[str, str]]:
    return _cached("panel", load_panel)


def model() -> dict:
    """Current targets for all three books plus a backtest computed from live history."""
    panel, cat_of = _panel_cached()
    if panel.empty or len(panel) <= warmup() + 30:
        return {"ok": False, "error": "not enough price history available right now",
                "books": {}, "backtest": None}

    def build() -> dict:
        i = len(panel) - 1
        books = {}
        for b in BOOKS:
            w = weights(b, panel, i, cat_of)
            by_class = {c: round(float(w[[s for s in w.index if cat_of[s] == c]].sum()), 4)
                        for c in CLASSES if any(cat_of[s] == c for s in w.index)}
            books[b] = {
                "label": BOOK_LABEL[b], "rebalance_days": BOOKS[b],
                "gross": round(float(w.abs().sum()), 4), "net": round(float(w.sum()), 4),
                "cash": round(1.0 - float(w.abs().sum()), 4),
                "net_by_class": by_class,
                "weights": [{"symbol": s, "category": cat_of[s], "weight": round(float(w[s]), 4)}
                            for s in w.index if abs(w[s]) > 1e-6],
            }
        score = trend_score(panel, i)
        return {
            "ok": True, "as_of": str(panel.index[-1].date()),
            "instruments": len(panel.columns),
            "trend_signal": {s: round(float(score[s]), 3) for s in panel.columns},
            "books": books,
            "backtest": backtest_table(panel, cat_of),
            "method": [
                "basket: equal weight per asset class, equal weight inside, monthly rebalance",
                "trend: sign of 1/3/12-month return, inverse-vol sized, can be short, weekly",
                "blend: 50% basket + 50% trend; gross never above 100% (no leverage)",
                "costs: 20bp per unit turnover; crypto shorts also pay 10%/yr funding",
                "crypto names pinned to the early-2023 top 6 to avoid look-ahead",
            ],
        }
    return _cached("model", build)


# --------------------------------------------------------------------------- forward paper ledger

_DDL = """
CREATE TABLE IF NOT EXISTS paper_books (
    book            text        NOT NULL,
    day             date        NOT NULL,
    equity          double precision NOT NULL,
    weights         jsonb       NOT NULL,
    prices          jsonb       NOT NULL,
    last_rebalance  date        NOT NULL,
    turnover        double precision NOT NULL DEFAULT 0,
    cost_usd        double precision NOT NULL DEFAULT 0,
    created_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (book, day)
)
"""


def _ensure_table(cur) -> None:
    cur.execute(_DDL)


def mark_forward(prev: dict, px: pd.Series, today: date, book: str, panel: pd.DataFrame,
                 cat_of: dict[str, str]) -> dict:
    """One forward step of the paper ledger. Pure function (no I/O) so it can be tested.

    prev: {"equity", "weights": {sym: w}, "prices": {sym: p}, "day": date, "last_rebalance": date}
    """
    held = {s: float(w) for s, w in prev["weights"].items()}
    days = max(1, (today - prev["day"]).days)
    port = 0.0
    growth: dict[str, float] = {}
    for s, w in held.items():
        p0 = prev["prices"].get(s)
        p1 = float(px[s]) if s in px.index and pd.notna(px[s]) else p0
        g = (p1 / p0 - 1.0) if p0 else 0.0
        growth[s] = g
        port += w * g
    short_crypto = sum(-w for s, w in held.items() if w < 0 and cat_of.get(s) == "crypto")
    equity = prev["equity"] * (1.0 + port - SHORT_FUNDING_DAILY * days * short_crypto)
    denom = 1.0 + port if abs(1.0 + port) > 1e-9 else 1.0
    drifted = {s: w * (1.0 + growth[s]) / denom for s, w in held.items()}

    last_reb = prev["last_rebalance"]
    turnover = cost_usd = 0.0
    if (today - last_reb).days >= BOOKS[book]:
        target = weights(book, panel, len(panel) - 1, cat_of)
        names = set(target.index) | set(drifted)
        turnover = sum(abs(float(target.get(s, 0.0)) - drifted.get(s, 0.0)) for s in names)
        cost_usd = equity * COST * turnover
        equity -= cost_usd
        drifted = {s: float(target[s]) for s in target.index if abs(target[s]) > 1e-9}
        last_reb = today
    prices = {s: float(px[s]) for s in px.index if pd.notna(px[s])}
    return {"equity": equity, "weights": drifted, "prices": prices, "day": today,
            "last_rebalance": last_reb, "turnover": turnover, "cost_usd": cost_usd}


def run_daily() -> dict:
    """Advance each paper book to the latest daily close. Idempotent: one row per book per day."""
    from . import db
    if not db.enabled():
        return {"ok": False, "reason": "database not configured"}
    panel, cat_of = load_panel(bars=420)
    if panel.empty or len(panel) <= warmup():
        return {"ok": False, "reason": "not enough price history"}
    today = panel.index[-1].date()
    px = panel.iloc[-1]
    out: dict[str, object] = {"day": str(today)}
    with db.get_conn() as conn, conn.cursor() as cur:
        _ensure_table(cur)
        for book in BOOKS:
            cur.execute("SELECT day, equity, weights, prices, last_rebalance FROM paper_books "
                        "WHERE book=%s ORDER BY day DESC LIMIT 1", (book,))
            row = cur.fetchone()
            if row and row[0] > today:
                # A row dated after the last finished close was marked on a live, unfinished bar.
                # Say so instead of reporting "up to date" while the book silently freezes.
                out[book] = f"latest row {row[0]} is after the last finished close {today}"
                continue
            if row and row[0] == today:
                out[book] = "up to date"
                continue
            if row is None:
                target = weights(book, panel, len(panel) - 1, cat_of)
                turnover = float(target.abs().sum())
                cost_usd = START_EQUITY * COST * turnover
                step = {"equity": START_EQUITY - cost_usd,
                        "weights": {s: float(target[s]) for s in target.index if abs(target[s]) > 1e-9},
                        "prices": {s: float(px[s]) for s in px.index},
                        "day": today, "last_rebalance": today,
                        "turnover": turnover, "cost_usd": cost_usd}
            else:
                prev = {"day": row[0], "equity": float(row[1]), "weights": row[2],
                        "prices": row[3], "last_rebalance": row[4]}
                step = mark_forward(prev, px, today, book, panel, cat_of)
            cur.execute(
                "INSERT INTO paper_books (book, day, equity, weights, prices, last_rebalance, "
                "turnover, cost_usd) VALUES (%s,%s,%s,%s::jsonb,%s::jsonb,%s,%s,%s) "
                "ON CONFLICT (book, day) DO NOTHING",
                (book, step["day"], step["equity"], json.dumps(step["weights"]),
                 json.dumps(step["prices"]), step["last_rebalance"], step["turnover"],
                 step["cost_usd"]))
            out[book] = round(step["equity"], 2)
        conn.commit()
    return {"ok": True, **out}


def paper_record() -> dict:
    """The forward paper ledger exactly as recorded — empty until the first daily mark."""
    from . import db
    if not db.enabled():
        return {"ok": False, "books": {}, "reason": "database not configured"}
    with db.get_conn() as conn, conn.cursor() as cur:
        _ensure_table(cur)
        conn.commit()
        cur.execute("SELECT book, day, equity, last_rebalance, cost_usd FROM paper_books "
                    "ORDER BY book, day")
        rows = cur.fetchall()
    books: dict[str, dict] = {}
    for book, day, equity, last_reb, cost in rows:
        b = books.setdefault(book, {"label": BOOK_LABEL.get(book, book), "start": str(day),
                                    "start_equity": START_EQUITY, "curve": [], "costs_usd": 0.0})
        b["curve"].append({"date": str(day), "equity": round(float(equity), 2)})
        b["costs_usd"] = round(b["costs_usd"] + float(cost or 0.0), 2)
        b["last_rebalance"] = str(last_reb)
    for b in books.values():
        last = b["curve"][-1]["equity"]
        b["equity"] = last
        b["return"] = round(last / START_EQUITY - 1.0, 4)
        b["days"] = len(b["curve"])
    return {"ok": True, "books": books,
            "note": "forward paper record from the first daily mark; never back-filled"}
