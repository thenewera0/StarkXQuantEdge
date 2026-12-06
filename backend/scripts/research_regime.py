"""Which allocation structure works in the CURRENT regime and over the full window?

Runs the SHIPPED module (app.allocation_books) so the measured thing is the deployed thing.
Prints trailing windows, calendar years, double-cost stress, and leave-one-class-out.

    python -m scripts.research_regime
"""
from __future__ import annotations

import warnings

warnings.filterwarnings("ignore")

from app import allocation_books as ab


def fmt(s: dict) -> str:
    return f"{s['return']*100:+6.1f}% dd{s['max_drawdown']*100:6.1f} S{s['sharpe']:5.2f}"


def main() -> None:
    panel, cat_of = ab.load_panel()
    print(f"panel {panel.index[0].date()} -> {panel.index[-1].date()}, {len(panel)} days, "
          f"{len(panel.columns)} names")
    for c in ab.CLASSES:
        print(f"  {c:12}", [s for s in panel.columns if cat_of[s] == c])
    t = ab.backtest_table(panel, cat_of)
    print(f"\nscored {t['from']} -> {t['to']} ({t['days']} days)")
    print(f"{'':8}" + "".join(f"{w+'d':>26}" for w in t["windows"]))
    for b in ab.BOOKS:
        print(f"{b:8}" + "".join(f"{fmt(t['by_window'][b][w]):>26}" for w in t["windows"]))
    print("\ncalendar years:")
    for b in ab.BOOKS:
        print(f"  {b:8}", "  ".join(f"{y}: {v*100:+6.1f}%" for y, v in t["by_year"][b].items()))
    print("\ndouble costs, full window:")
    for b in ab.BOOKS:
        print(f"  {b:8}", fmt(t["double_cost_full_window"][b]))
    print("\ncorrelation basket vs trend:", t["corr_basket_trend"])
    print("\nleave one class out (full window):")
    for c in ab.CLASSES:
        cols = [s for s in panel.columns if cat_of[s] != c]
        sub, sc = panel[cols], {s: cat_of[s] for s in cols}
        row = {b: ab._stats(ab.backtest(b, sub, sc)) for b in ab.BOOKS}
        print(f"  without {c:12}", "  ".join(f"{b} {fmt(row[b])}" for b in ab.BOOKS))


if __name__ == "__main__":
    main()
