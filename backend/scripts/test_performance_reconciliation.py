"""Test: every P&L number on every screen comes from ONE definition and agrees to the cent.

Before 2026-12-06 the Overview (/performance, /performance/by-strategy) priced trades as
r_net x a reconstructed Kelly risk budget while the Summary panel and /stats priced the same trades
as net return x $1,000. Same 417 trades, two answers: -$240.81 and +$938.13, and two win counts
(160 vs 168). This fails if any endpoint drifts from the database's own sum again.
"""

from __future__ import annotations

import sys
from pathlib import Path
from dotenv import load_dotenv

backend_dir = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(backend_dir))
load_dotenv(backend_dir / ".env")

from app import db, performance, persistence

SIZE = 1000.0
CORE = "(s.strategy = 'core' or s.strategy is null) and s.shadow = false"


def main() -> int:
    if not db.enabled():
        print("SKIP: Database not connected.")
        return 0
    fails = 0

    def check(name: str, ok: bool, detail: str = "") -> None:
        nonlocal fails
        print(f"  {'PASS' if ok else 'FAIL'}  {name} {detail}")
        fails += 0 if ok else 1

    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(f"""select count(*), count(*) filter (where o.pnl > 0), coalesce(sum(o.pnl), 0)
                        from outcomes o join signals s on s.id = o.signal_id
                        where o.result is not null and o.pnl is not null and {CORE}""")
        n, wins, s_pnl = cur.fetchone()
        cur.execute("""select count(*), coalesce(sum(o.pnl), 0) from outcomes o join signals s on s.id = o.signal_id
                       where o.result is not null and o.pnl is not null and s.strategy = 'flash'""")
        fn, f_pnl = cur.fetchone()
    gt = round(float(s_pnl) * SIZE, 2)
    fgt = round(float(f_pnl) * SIZE, 2)
    print(f"ground truth core: {n} trades, {wins} wins, ${gt:+.2f} | flash: {fn} trades, ${fgt:+.2f}")

    perf = performance.performance(trade_size=SIZE)
    bys = performance.by_strategy(SIZE)
    summ = performance.summary(SIZE)
    stats = persistence.accuracy_stats(strategy="core")
    fperf = performance.performance(trade_size=SIZE, strategy="flash")

    check("/performance core P&L", abs(perf["combined"]["realized_pnl_usd"] - gt) < 0.01, f"{perf['combined']['realized_pnl_usd']}")
    check("/performance/by-strategy core P&L", abs(bys["strategies"]["core"]["realized_pnl_usd"] - gt) < 0.01, f"{bys['strategies']['core']['realized_pnl_usd']}")
    check("/summary all-time P&L", abs(summ["all_time"]["realized_pnl_usd"] - gt) < 0.01, f"{summ['all_time']['realized_pnl_usd']}")
    check("trade counts agree", perf["combined"]["closed_trades"] == bys["strategies"]["core"]["trades"] == summ["all_time"]["trades"] == stats["resolved"] == n)
    check("win counts agree", perf["combined"]["wins"] == bys["strategies"]["core"]["wins"] == summ["all_time"]["wins"] == stats["wins"] == wins,
          f"{perf['combined']['wins']} {bys['strategies']['core']['wins']} {summ['all_time']['wins']} {stats['wins']} {wins}")
    check("ledger_status.reconciled is computed, not asserted", perf["ledger_status"]["reconciled"] is True and perf["ledger_status"]["delta_usd"] == 0.0)
    flash_key = "flash (paper)" if "flash (paper)" in bys["strategies"] else "flash"
    check("flash P&L agrees across endpoints", abs(fperf["combined"]["realized_pnl_usd"] - fgt) < 0.01
          and abs(bys["strategies"][flash_key]["realized_pnl_usd"] - fgt) < 0.01,
          f"{fperf['combined']['realized_pnl_usd']} {bys['strategies'][flash_key]['realized_pnl_usd']}")
    # Risk panel: the core book's realised P&L must be the same dollars, not raw return fractions
    # (it used to report a 0.09% drawdown on a book that had given back $884).
    from app import scanner, portfolio
    book = scanner._book_state(force=True)
    check("risk book realised $ == ledger", abs(book["realized_usd"] - gt) < 0.01, f"{book['realized_usd']}")
    check("risk book equity == account + ledger", abs(book["book_equity"] - (book["equity"] + gt)) < 0.01)
    check("drawdown brake stays off (user decision 2026-12-07)", book["budget"]["throttle"] == 1.0)

    # Fund page: its 90-day sleeve dollars must equal the DB sum over the same window.
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(f"""select count(*), coalesce(sum(o.pnl), 0) from outcomes o join signals s on s.id = o.signal_id
                        where o.pnl is not null and {CORE} and o.resolved_at > now() - interval '90 days'
                          and coalesce(s.initial_stop, s.stop) is not null and s.entry is not null
                          and s.entry <> 0 and coalesce(s.initial_stop, s.stop) <> s.entry""")
        wn, wsum = cur.fetchone()
    core_sleeve = next((x for x in portfolio.allocate(1000)["sleeves"] if x["name"] == "core"), None)
    if wn:
        check("Fund core sleeve 90d $ == DB", core_sleeve is not None and core_sleeve["trades"] == wn
              and abs(core_sleeve["pnl_usd"] - round(float(wsum) * SIZE, 2)) < 0.01,
              f"{core_sleeve and core_sleeve['pnl_usd']} vs {round(float(wsum) * SIZE, 2)}")

    inj = performance.performance(trade_size=SIZE, strategy="x' or '1'='1")
    check("strategy filter is parameterised (no SQL injection)", inj.get("combined", {}).get("closed_trades") == 0)

    print("SUCCESS" if not fails else f"FAILED ({fails})")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
