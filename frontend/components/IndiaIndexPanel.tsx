"use client";

import { useCallback, useEffect, useState } from "react";
import { fetchNsePaper, type NsePaper } from "@/lib/api";
import { Card } from "./ui";
import { IndianRupee, RefreshCw, XCircle } from "lucide-react";

const pct = (n: number | null | undefined, d = 2) =>
  n == null || Number.isNaN(n) ? "—" : `${n >= 0 ? "+" : ""}${(n * 100).toFixed(d)}%`;
const tone = (n: number | null | undefined) =>
  n == null ? "text-[var(--ink-muted)]" : n > 0 ? "text-[var(--profit)]" : n < 0 ? "text-[var(--loss)]" : "text-[var(--ink)]";
const inr = (n: number) => `₹${n.toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;

export function IndiaIndexPanel() {
  const [m, setM] = useState<NsePaper | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try { setM(await fetchNsePaper()); setError(null); }
    catch (e) { setError(e instanceof Error ? e.message : "Failed"); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const order = ["NIFTY", "SENSEX", "BANKNIFTY", "NIFTYIT"];
  const p = m?.paper;

  return (
    <Card className="card-pad">
      <div className="mb-4 flex items-start justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-gradient-to-br from-[#FF9933] to-[#138808]">
            <IndianRupee size={16} className="text-white" />
          </span>
          <div>
            <h3 className="text-[13.5px] font-semibold text-[var(--ink)]">India (NSE) · Index Dip-Buy</h3>
            <p className="text-[11px] text-[var(--ink-muted)]">{m?.strategy ?? "—"} · paper</p>
          </div>
        </div>
        <button onClick={load} className="flex items-center gap-1 text-xs text-[var(--ink-muted)] transition-colors hover:text-[var(--ink)]">
          <RefreshCw size={12} className={loading ? "animate-spin" : ""} /> Refresh
        </button>
      </div>

      {error && <div className="mb-3 text-sm text-[var(--loss)]">{error}</div>}
      {loading && !m && <div className="mb-3 text-[12px] text-[var(--ink-muted)]">Loading 12 years of NSE history…</div>}

      {m && (
        <>
          <div className="mb-1.5 text-[10px] font-medium uppercase tracking-wider text-[var(--ink-muted)]">
            Live state · last completed session
          </div>
          <div className="mb-4 overflow-x-auto rounded-xl border border-[var(--line)]">
            <table className="w-full text-[11.5px]">
              <thead>
                <tr className="text-[10px] uppercase tracking-wider text-[var(--ink-muted)]">
                  <th className="px-3 py-2 text-left font-medium">Index</th>
                  <th className="px-2 py-2 text-right font-medium">Close</th>
                  <th className="px-2 py-2 text-right font-medium">Trend</th>
                  <th className="px-2 py-2 text-right font-medium">RSI(2)</th>
                  <th className="px-2 py-2 text-left font-medium">Status</th>
                  <th className="px-3 py-2 text-right font-medium">Backtest since 2014</th>
                </tr>
              </thead>
              <tbody>
                {order.map((k) => {
                  const ix = m.indices[k];
                  if (!ix) return null;
                  const s = ix.state, b = ix.backtest;
                  return (
                    <tr key={k} className="border-t border-[var(--line)]">
                      <td className="px-3 py-2 font-medium text-[var(--ink)]">
                        {k}{ix.primary && <span className="ml-1.5 text-[9.5px] text-[var(--accent-bright)]">PRIMARY</span>}
                      </td>
                      <td className="px-2 py-2 text-right tabular-nums text-[var(--ink)]">{s ? s.close.toLocaleString("en-IN") : "—"}</td>
                      <td className={`px-2 py-2 text-right ${s ? (s.uptrend ? "text-[var(--profit)]" : "text-[var(--loss)]") : ""}`}>
                        {s ? (s.uptrend ? "Up" : "Down") : "—"}
                      </td>
                      <td className="px-2 py-2 text-right tabular-nums text-[var(--ink)]">{s ? s.rsi2.toFixed(0) : "—"}</td>
                      <td className="px-2 py-2 text-[var(--ink-secondary)]">
                        {ix.error ? <span className="text-[var(--loss)]">data error</span>
                          : !s ? "—"
                          : s.entry_signal ? <b className="text-[var(--profit)]">ENTRY</b>
                          : !s.uptrend ? "Waiting: below 200-day avg"
                          : `Waiting for a dip (RSI(2) < 10)`}
                      </td>
                      <td className="px-3 py-2 text-right tabular-nums">
                        {b?.net_per_trade != null ? (
                          <span>
                            <span className={tone(b.net_per_trade)}>{pct(b.net_per_trade)}</span>
                            <span className="text-[var(--ink-muted)]"> /trade · {b.trades} trades · {b.per_year}/yr · t={b.t_stat}</span>
                          </span>
                        ) : "—"}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <div className="mb-1.5 text-[10px] font-medium uppercase tracking-wider text-[var(--ink-muted)]">
            Forward paper trades · {p ? inr(p.notional_inr) : "—"} per trade
          </div>
          {p && (p.open.length + p.closed.length) > 0 ? (
            <div className="mb-4 space-y-1">
              {[...p.open, ...p.closed].slice(0, 12).map((t) => (
                <div key={`${t.symbol}-${t.opened_day}`} className="flex items-center justify-between rounded-lg surface-raised px-3 py-1.5 text-[11.5px]">
                  <span className="text-[var(--ink)]">{t.symbol} · long {t.entry.toLocaleString("en-IN")} · {t.opened_day}</span>
                  {t.status === "open" ? <span className="text-[var(--accent-bright)]">OPEN</span> : (
                    <span className={tone(t.net_pct)}>{pct(t.net_pct)} · {t.pnl_inr != null ? inr(t.pnl_inr) : ""} · {t.reason}</span>
                  )}
                </div>
              ))}
              <div className="pt-1 text-[11px] text-[var(--ink-muted)]">
                Closed {p.closed_count} · net <span className={tone(p.net_pnl_inr)}>{inr(p.net_pnl_inr)}</span>
              </div>
            </div>
          ) : (
            <div className="mb-4 rounded-xl surface-raised px-3 py-2.5 text-[12px] text-[var(--ink-secondary)]">
              No trades yet. This rule fires about 8 times a year per index, only after a sharp dip in an uptrend.
              Checked daily at 15:50 IST.
            </div>
          )}

          <div className="rounded-xl border border-[var(--line)] p-3">
            <div className="mb-1 flex items-center gap-1.5 text-[10px] font-medium uppercase tracking-wider text-[var(--ink-muted)]">
              <XCircle size={11} /> Tested on NSE history and rejected
            </div>
            <ul className="space-y-0.5 text-[10.5px] text-[var(--ink-muted)]">
              {m.failed_tests.map((f) => <li key={f}>· {f}</li>)}
            </ul>
          </div>

          <ol className="mt-3 space-y-0.5 text-[10.5px] text-[var(--ink-muted)]">
            {m.rules.map((r, i) => <li key={i}>{i + 1}. {r}</li>)}
          </ol>
        </>
      )}
    </Card>
  );
}
