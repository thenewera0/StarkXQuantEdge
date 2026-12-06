"""Recompute outcomes.r_net from the trade's own realized return. Idempotent; dry run by default.

r_net was written by several generations of resolver code. On 348 of 417 core trades it disagreed
with the trade's net return (`pnl`), sometimes in sign: a BNB long that exited at a ratcheted stop
for +0.175% was stored as -1.04R. The current resolver computes r_net = pnl / initial stop
distance (app/resolver.py::_finalize); this applies the same formula to every closed row so the
per-trade R shown in the trade logs agrees with the dollars.

    python -m scripts.repair_r_net            # report only
    python -m scripts.repair_r_net --apply    # write
"""
from __future__ import annotations

import sys

from app import db

SQL_ROWS = """
select o.signal_id, s.entry, coalesce(s.initial_stop, s.stop), o.pnl, o.r_net
from outcomes o join signals s on s.id = o.signal_id
where o.pnl is not null and s.entry is not null and coalesce(s.initial_stop, s.stop) is not null
"""


def main(apply: bool) -> None:
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(SQL_ROWS)
        fixes = []
        for sid, entry, stop, pnl, r_net in cur.fetchall():
            entry, stop, pnl = float(entry), float(stop), float(pnl)
            frac = abs(entry - stop) / entry if entry else 0.0
            if frac <= 0:
                continue
            r = round(pnl / frac, 4)
            if r_net is None or abs(float(r_net) - r) > 0.005:
                fixes.append((r, sid))
        print(f"{len(fixes)} rows to correct")
        if apply and fixes:
            cur.executemany("update outcomes set r_net = %s where signal_id = %s", fixes)
            conn.commit()
            print("applied")


if __name__ == "__main__":
    main("--apply" in sys.argv)
