"""Invariants for app.allocation_books (basket / trend hedge / blend + forward paper ledger).

    python -m scripts.test_allocation_books
"""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd

from app import allocation_books as ab

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


def synthetic(n: int = 600, seed: int = 7) -> tuple[pd.DataFrame, dict[str, str]]:
    rng = np.random.default_rng(seed)
    cats = {"BTC": "crypto", "ETH": "crypto", "EUR": "forex", "GLD": "commodities",
            "OIL": "commodities", "SPX": "indices", "TNX": "rates"}
    idx = pd.date_range("2024-01-01", periods=n, freq="D", tz="UTC")
    drift = {"BTC": -0.002, "ETH": 0.001, "EUR": 0.0, "GLD": 0.0005, "OIL": -0.0005,
             "SPX": 0.0004, "TNX": 0.0}
    data = {s: 100 * np.exp(np.cumsum(drift[s] + 0.02 * rng.standard_normal(n))) for s in cats}
    return pd.DataFrame(data, index=idx), cats


def main() -> None:
    panel, cat_of = synthetic()
    i = 400

    # 1. no look-ahead: changing rows after i must not change weights at i
    future = panel.copy()
    future.iloc[i + 1:] *= 3.0
    for b in ab.BOOKS:
        w1, w2 = ab.weights(b, panel, i, cat_of), ab.weights(b, future, i, cat_of)
        check(f"{b}: weights at i ignore rows after i", np.allclose(w1.values, w2.values))

    # 2. no leverage, equal class budgets, blend is exactly half/half
    for b in ab.BOOKS:
        w = ab.weights(b, panel, i, cat_of)
        check(f"{b}: gross <= 1", float(w.abs().sum()) <= 1.0 + 1e-9, f"gross={w.abs().sum():.4f}")
    wb = ab.weights("basket", panel, i, cat_of)
    per_class = {c: float(wb[[s for s in wb.index if cat_of[s] == c]].sum()) for c in set(cat_of.values())}
    check("basket: every class gets an equal budget",
          max(per_class.values()) - min(per_class.values()) < 1e-9, str(per_class))
    check("basket: long only", bool((wb >= 0).all()))
    wt = ab.weights("trend", panel, i, cat_of)
    check("trend: a falling asset is held short", wt["BTC"] < 0, f"BTC={wt['BTC']:.4f}")
    wbl = ab.weights("blend", panel, i, cat_of)
    check("blend = 0.5 basket + 0.5 trend", np.allclose(wbl.values, 0.5 * wb.values + 0.5 * wt.values))

    # 3. backtest: flat prices and zero cost -> equity exactly 1
    flat = pd.DataFrame(100.0, index=panel.index, columns=panel.columns)
    eq = ab.backtest("basket", flat, cat_of, cost=0.0, funding=0.0)
    check("backtest: flat prices, no cost -> equity 1.0", abs(float(eq.iloc[-1]) - 1.0) < 1e-12)
    eq_c = ab.backtest("basket", flat, cat_of)
    check("backtest: costs are charged", float(eq_c.iloc[-1]) < 1.0)

    # 4. paper ledger arithmetic
    d0 = date(2026, 12, 1)
    prev = {"equity": 10_000.0, "weights": {"SPX": 0.5}, "prices": {"SPX": 100.0},
            "day": d0, "last_rebalance": d0}
    px = panel.iloc[-1].copy()
    px["SPX"] = 110.0
    step = ab.mark_forward(prev, px, d0 + timedelta(days=1), "basket", panel, cat_of)
    check("ledger: +10% on a 50% position -> +5% equity", abs(step["equity"] - 10_500.0) < 1e-6,
          f"{step['equity']}")
    check("ledger: no rebalance before the cadence", step["turnover"] == 0.0 and step["last_rebalance"] == d0)
    check("ledger: weight drifts with price", abs(step["weights"]["SPX"] - 0.55 / 1.05) < 1e-9,
          f"{step['weights']['SPX']}")
    step2 = ab.mark_forward({**prev, "prices": {"SPX": 110.0}}, px, d0 + timedelta(days=ab.BOOKS["basket"]),
                            "basket", panel, cat_of)
    check("ledger: rebalances once the cadence elapses", step2["last_rebalance"] == d0 + timedelta(days=21)
          and step2["turnover"] > 0 and step2["cost_usd"] > 0)
    check("ledger: rebalance lands on target weights",
          np.isclose(sum(abs(v) for v in step2["weights"].values()),
                     float(ab.weights("basket", panel, len(panel) - 1, cat_of).abs().sum())))
    short = {"equity": 10_000.0, "weights": {"BTC": -0.2}, "prices": {"BTC": float(px["BTC"])},
             "day": d0, "last_rebalance": d0}
    s3 = ab.mark_forward(short, px, d0 + timedelta(days=3), "trend", panel, cat_of)
    expect = 10_000.0 * (1 - ab.SHORT_FUNDING_DAILY * 3 * 0.2)
    check("ledger: crypto shorts pay funding per day", abs(s3["equity"] - expect) < 1e-6,
          f"{s3['equity']} vs {expect}")

    # 5. picks: diversified, no Micro duplicates, pinned crypto (needs the catalog; skip if offline)
    try:
        p = ab.picks()
        syms = [x["symbol"] for x in p]
        check("picks: no MICRO duplicates", not any("MICRO" in s.upper() for s in syms))
        check("picks: crypto is the pinned early-2023 set",
              [x["symbol"] for x in p if x["category"] == "crypto"] == list(ab.CRYPTO_PINNED))
        comm_groups = {x.get("group") for x in p if x["category"] == "commodities"}
        check("picks: commodities span several sub-groups", len(comm_groups) >= 4, str(comm_groups))
        idx_groups = {x.get("group") for x in p if x["category"] == "indices"}
        check("picks: indices are not all US", len(idx_groups) >= 3, str(idx_groups))
    except Exception as exc:  # noqa: BLE001
        print(f"SKIP picks (catalog unavailable: {exc})")

    print(f"\n{'ALL PASS' if not FAILS else str(len(FAILS)) + ' FAILED: ' + ', '.join(FAILS)}")
    raise SystemExit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
