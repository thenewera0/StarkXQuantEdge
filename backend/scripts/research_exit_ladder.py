"""Does the 4-tier breakeven/profit-lock/trailing ladder (added 2026-10-09) help or hurt core?

Replays every resolved LIVE core crypto-long 4h signal through the real `resolver._resolve_one`
twice: as deployed (with the ladder) and with the ladder switched off (fixed stop + partial
booking at 0.20R + target, which is what the 16,338-signal exit study measured as best).
Same signals, same bars, same costs: only the exit rule differs.

    python -m scripts.research_exit_ladder
"""
from __future__ import annotations

import inspect
import textwrap
import warnings

warnings.filterwarnings("ignore")

import numpy as np
import pandas as pd

from app import db, resolver
from app.config import settings

LADDER_HEAD = "        if risk_dist > 0:\n            if strategy == \"flash\":"   # inside the bar loop


def _no_ladder_fn():
    """Build a copy of _resolve_one whose progressive ladder never fires."""
    src = textwrap.dedent(inspect.getsource(resolver._resolve_one)).replace("\r\n", "\n")
    assert src.count(LADDER_HEAD) == 1, "ladder block moved — update LADDER_HEAD"
    src = src.replace(LADDER_HEAD, LADDER_HEAD.replace("if risk_dist > 0:", "if False:"), 1)
    src = src.replace("def _resolve_one(", "def _resolve_one_no_ladder(", 1)
    ns: dict = {}
    exec(compile(src, "<no_ladder>", "exec"), resolver.__dict__, ns)
    return ns["_resolve_one_no_ladder"]


RATCHET = "                current_stop = max(current_stop, be_fees_px) if direction == \"long\" else min(current_stop, be_fees_px)"


def _measured_design_fn():
    """No ladder AND no breakeven ratchet after the partial: book half at 0.20R, keep the original
    stop on the runner. This is the exit the 16,338-signal study actually measured."""
    src = textwrap.dedent(inspect.getsource(resolver._resolve_one)).replace("\r\n", "\n")
    assert src.count(LADDER_HEAD) == 1 and src.count(RATCHET) == 1, "resolver changed — update patterns"
    src = src.replace(LADDER_HEAD, LADDER_HEAD.replace("if risk_dist > 0:", "if False:"), 1)
    src = src.replace(RATCHET, "                pass  # runner keeps its original stop", 1)
    src = src.replace("def _resolve_one(", "def _resolve_one_measured(", 1)
    ns: dict = {}
    exec(compile(src, "<measured>", "exec"), resolver.__dict__, ns)
    return ns["_resolve_one_measured"]


def main() -> None:
    no_ladder = _no_ladder_fn()
    measured = _measured_design_fn()
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("""
            select s.id, s.symbol, coalesce(s.market,'crypto'), s.interval, s.label, s.entry, coalesce(s.initial_stop, s.stop),
                   s.target, s.atr, s.price, s.as_of, o.r_net, o.result, s.created_at
            from signals s join outcomes o on o.signal_id = s.id
            where not coalesce(s.shadow,false) and coalesce(s.strategy,'core')='core'
              and coalesce(s.market,'crypto')='crypto' and s.interval='4h' and s.direction='long'
              and o.r_net is not null
            order by s.created_at""")
        rows = cur.fetchall()
    print(f"{len(rows)} resolved live core crypto-long 4h trades")

    cache: dict[str, pd.DataFrame] = {}
    out = []
    for (sid, sym, mkt, itv, label, entry, stop, target, atr, price, as_of, r_stored, res, created) in rows:
        if sym not in cache:
            try:
                # Full history back to July: the resolver's own fetch only covers recent bars,
                # which silently replays old trades against bars from months later.
                from app.data.binance import fetch_klines_history
                cache[sym] = fetch_klines_history(sym, itv, 1200)
            except Exception:
                cache[sym] = pd.DataFrame()
        df = cache[sym]
        fut = df[df.index > as_of] if not df.empty else df
        if fut.empty or (fut.index[0] - as_of) > pd.Timedelta(hours=8):
            continue    # history does not start right after the signal: not replayable
        entry, stop, target = float(entry), float(stop), float(target)
        atr_pct = abs(float(atr)) / float(price) if atr is not None and price else abs(entry - stop) / entry
        args = (sym, mkt, itv, "long", entry, stop, target, atr_pct, fut, settings.resolver_max_hold_bars)
        a = resolver._resolve_one(*args, strategy="core")
        b = no_ladder(*args, strategy="core")
        c = measured(*args, strategy="core")
        if any(x is None or x.get("r_net") is None for x in (a, b, c)):
            continue
        out.append({"id": sid, "month": str(created)[:7], "stored": float(r_stored),
                    "ladder": a["r_net"], "no_ladder": b["r_net"],
                    "res_ladder": a["result"], "res_no": b["result"],
                    "measured": c["r_net"], "res_measured": c["result"]})
    d = pd.DataFrame(out)
    if d.empty:
        print("no replayable trades (candle history unavailable)")
        return
    print(f"replayed {len(d)} (candle history covers them)")
    print(f"  stored r_net mean {d.stored.mean():+.3f}R; replay-with-ladder vs stored, mean abs diff: {np.abs(d.ladder - d.stored).mean():.3f}R")
    print(f"\n{'':14}{'n':>5}{'ladder':>10}{'no ladder':>11}{'diff':>9}")
    for m, g in list(d.groupby("month")) + [("ALL", d)]:
        print(f"  {m:12}{len(g):>5}{g.ladder.mean():>+10.3f}{g.no_ladder.mean():>+11.3f}"
              f"{(g.no_ladder - g.ladder).mean():>+9.3f}")
    diff = d.no_ladder - d.ladder
    se = diff.std(ddof=1) / np.sqrt(len(diff))
    print(f"\n  paired diff (no ladder - ladder): {diff.mean():+.3f}R/trade, t={diff.mean()/se:.2f}, "
          f"changed trades {int((diff.abs() > 1e-9).sum())}/{len(d)}")
    print(f"  hit rate: ladder {(d.ladder > 0).mean():.1%}  no ladder {(d.no_ladder > 0).mean():.1%}")
    print("  exit mix with ladder:", d.res_ladder.value_counts().to_dict())
    print("  exit mix without   :", d.res_no.value_counts().to_dict())

    print("\nMEASURED DESIGN (no ladder, runner keeps its ORIGINAL stop after the 0.20R partial):")
    for m, g in list(d.groupby("month")) + [("ALL", d)]:
        print(f"  {m:12}{len(g):>5}  deployed {g.ladder.mean():+.3f}R   measured design {g.measured.mean():+.3f}R")
    dm = d.measured - d.ladder
    sem = dm.std(ddof=1) / np.sqrt(len(dm))
    print(f"  paired diff (measured - deployed): {dm.mean():+.3f}R/trade, t={dm.mean()/sem:.2f}")
    print(f"  hit rate measured {(d.measured > 0).mean():.1%}; exit mix:", d.res_measured.value_counts().to_dict())
    print(f"  sum R: deployed {d.ladder.sum():+.1f}   measured design {d.measured.sum():+.1f}")
    # does it hold in both halves (not one lucky stretch)?
    h = len(d) // 2
    for name, part in (("first half", d.iloc[:h]), ("second half", d.iloc[h:])):
        print(f"  {name}: deployed {part.ladder.mean():+.3f}  measured {part.measured.mean():+.3f}")


if __name__ == "__main__":
    main()
