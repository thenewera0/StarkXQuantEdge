"use client";

import { useCallback, useEffect, useState } from "react";
import {
  fetchAllocationBooks, fetchPaperBooks, type AllocationBooks, type PaperBooks, type BookStats,
} from "@/lib/api";
import { Card } from "./ui";
import { Layers, RefreshCw, FlaskConical, AlertTriangle } from "lucide-react";

const ORDER = ["basket", "trend", "blend"] as const;
const SHORT: Record<string, string> = { basket: "Basket", trend: "Trend hedge", blend: "50/50 blend" };
const CLASS_LABEL: Record<string, string> = {
  crypto: "Crypto", forex: "Forex", commodities: "Commod.", indices: "Indices", rates: "Rates",
};
const pct = (n: number | null | undefined, d = 1) =>
  n == null || Number.isNaN(n) ? "—" : `${n >= 0 ? "+" : ""}${(n * 100).toFixed(d)}%`;
const tone = (n: number | null | undefined) =>
  n == null ? "text-[var(--ink-muted)]" : n > 0 ? "text-[var(--profit)]" : n < 0 ? "text-[var(--loss)]" : "text-[var(--ink)]";
const winLabel = (w: string, last: boolean) =>
  last ? "Full" : w === "365" ? "1y" : w === "730" ? "2y" : `${w}d`;

export function AllocationBooksPanel() {
  const [m, setM] = useState<AllocationBooks | null>(null);
  const [paper, setPaper] = useState<PaperBooks | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [a, p] = await Promise.all([fetchAllocationBooks(), fetchPaperBooks()]);
      setM(a); setPaper(p); setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed");
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => { load(); }, [load]);

  const bt = m?.backtest ?? null;
  const wins = bt?.windows ?? [];

  return (
    <Card className="card-pad">
      <div className="mb-4 flex items-start justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-gradient-to-br from-[var(--accent)] to-[var(--profit)]">
            <Layers size={16} className="text-white" />
          </span>
          <div>
            <h3 className="text-[13.5px] font-semibold text-[var(--ink)]">Allocation Books: Basket vs Trend Hedge</h3>
            <p className="text-[11px] text-[var(--ink-muted)]">
              {m?.as_of ? `As of ${m.as_of} · ${m.instruments} instruments · 5 asset classes` : "—"}
            </p>
          </div>
        </div>
        <button onClick={load} className="flex items-center gap-1 text-xs text-[var(--ink-muted)] transition-colors hover:text-[var(--ink)]">
          <RefreshCw size={12} className={loading ? "animate-spin" : ""} /> Refresh
        </button>
      </div>

      {error && <div className="mb-3 text-sm text-[var(--loss)]">{error}</div>}
      {m && !m.ok && <div className="mb-3 text-sm text-[var(--warn,#FFB020)]">{m.error ?? "Model unavailable"}</div>}
      {loading && !m && <div className="mb-3 text-[12px] text-[var(--ink-muted)]">Loading ~3 years of daily history…</div>}

      <div className="mb-4 flex items-start gap-2 rounded-xl border border-[#FFB020]/30 bg-[#FFB020]/10 p-3">
        <AlertTriangle size={15} className="mt-0.5 shrink-0 text-[#FFB020]" />
        <p className="text-[11.5px] leading-relaxed text-[var(--ink-secondary)]">
          <b className="text-[var(--ink)]">Nothing here is profitable in the current market.</b> The long-only
          basket earned in 2023–25 and is losing in 2026, when every asset class fell together. The trend hedge can
          go short, but on its own it is <b>not</b> a proven edge (weak Sharpe, negative at double costs). The blend is
          a way to <b>lose less</b> in a falling market, at the cost of earning less in a rising one. All three now run
          as forward paper books, so their real results can be compared.
        </p>
      </div>

      {/* Backtest by window */}
      {bt && (
        <div className="mb-4">
          <div className="mb-1.5 text-[10px] font-medium uppercase tracking-wider text-[var(--ink-muted)]">
            Backtest · walk-forward, costed · {bt.from} → {bt.to}
          </div>
          <div className="overflow-x-auto rounded-xl border border-[var(--line)]">
            <table className="w-full text-[11.5px]">
              <thead>
                <tr className="text-[10px] uppercase tracking-wider text-[var(--ink-muted)]">
                  <th className="px-3 py-2 text-left font-medium">Book</th>
                  {wins.map((w, i) => (
                    <th key={w} className="px-2 py-2 text-right font-medium">{winLabel(w, i === wins.length - 1)}</th>
                  ))}
                  <th className="px-2 py-2 text-right font-medium">Max DD</th>
                  <th className="px-3 py-2 text-right font-medium">Sharpe</th>
                </tr>
              </thead>
              <tbody>
                {ORDER.map((b) => {
                  const rows = bt.by_window[b];
                  if (!rows) return null;
                  const full: BookStats | undefined = rows[wins[wins.length - 1]];
                  return (
                    <tr key={b} className="border-t border-[var(--line)]">
                      <td className="px-3 py-2 font-medium text-[var(--ink)]">{SHORT[b]}</td>
                      {wins.map((w) => (
                        <td key={w} className={`px-2 py-2 text-right tabular-nums ${tone(rows[w]?.return)}`}>
                          {pct(rows[w]?.return)}
                        </td>
                      ))}
                      <td className="px-2 py-2 text-right tabular-nums text-[var(--loss)]">{pct(full?.max_drawdown)}</td>
                      <td className="px-3 py-2 text-right tabular-nums text-[var(--ink)]">{full ? full.sharpe.toFixed(2) : "—"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <div className="mt-1.5 flex flex-wrap gap-x-4 gap-y-0.5 text-[10.5px] text-[var(--ink-muted)]">
            {ORDER.map((b) => (
              <span key={b}>
                {SHORT[b]} by year:{" "}
                {Object.entries(bt.by_year[b] ?? {}).map(([y, v]) => (
                  <span key={y} className={`mr-1.5 ${tone(v)}`}>{y} {pct(v, 0)}</span>
                ))}
              </span>
            ))}
            <span>
              Double costs (full window): {ORDER.map((b) => `${SHORT[b]} ${pct(bt.double_cost_full_window[b]?.return)}`).join(" · ")}
            </span>
            <span>Daily correlation basket↔trend: {bt.corr_basket_trend.toFixed(2)}</span>
          </div>
          {bt.data_note && (
            <div className="mt-1.5 text-[10.5px] text-[#FFB020]">{bt.data_note}</div>
          )}
        </div>
      )}

      {/* Current positioning */}
      {m?.ok && (
        <div className="mb-4">
          <div className="mb-1.5 text-[10px] font-medium uppercase tracking-wider text-[var(--ink-muted)]">
            Target positioning today (net by class, + long / − short)
          </div>
          <div className="space-y-1.5">
            {ORDER.map((b) => {
              const book = m.books[b];
              if (!book) return null;
              return (
                <div key={b} className="rounded-xl surface-raised px-3 py-2">
                  <div className="flex items-center justify-between text-[11.5px]">
                    <span className="font-medium text-[var(--ink)]">{SHORT[b]}</span>
                    <span className="text-[var(--ink-muted)]">
                      gross {pct(book.gross, 0).replace("+", "")} · net {pct(book.net, 0)} · cash {pct(book.cash, 0).replace("+", "")} · rebalance every {book.rebalance_days}d
                    </span>
                  </div>
                  <div className="mt-1 flex flex-wrap gap-x-3 text-[10.5px]">
                    {Object.entries(book.net_by_class).map(([c, v]) => (
                      <span key={c} className={tone(v)}>{CLASS_LABEL[c] ?? c} {pct(v, 0)}</span>
                    ))}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Forward paper record */}
      <div className="mb-1.5 flex items-center gap-1.5 text-[10px] font-medium uppercase tracking-wider text-[var(--ink-muted)]">
        <FlaskConical size={11} /> Forward paper record · $10,000 each · never back-filled
      </div>
      {paper && paper.ok && Object.keys(paper.books).length > 0 ? (
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
          {ORDER.map((b) => {
            const p = paper.books[b];
            if (!p) return null;
            return (
              <div key={b} className="rounded-xl surface-raised px-3 py-2.5">
                <div className="text-[11px] text-[var(--ink-muted)]">{SHORT[b]}</div>
                <div className="mt-0.5 text-[15px] font-semibold tabular-nums text-[var(--ink)]">
                  ${p.equity.toLocaleString(undefined, { maximumFractionDigits: 2 })}
                </div>
                <div className={`text-[11px] tabular-nums ${tone(p.return)}`}>
                  {pct(p.return, 2)} since {p.start} · {p.days} mark{p.days === 1 ? "" : "s"}
                </div>
                <div className="text-[10.5px] text-[var(--ink-muted)]">costs paid ${p.costs_usd.toFixed(2)}</div>
              </div>
            );
          })}
        </div>
      ) : (
        <div className="rounded-xl surface-raised px-3 py-2.5 text-[12px] text-[var(--ink-secondary)]">
          {paper == null ? "—" : paper.ok ? "No marks yet. The first daily mark is taken shortly after the server starts." : (paper.reason ?? "Unavailable")}
        </div>
      )}

      {m?.method && (
        <ol className="mt-4 space-y-0.5 border-t border-[var(--line)] pt-3 text-[10.5px] text-[var(--ink-muted)]">
          {m.method.map((r, i) => <li key={i}>{i + 1}. {r}</li>)}
        </ol>
      )}
    </Card>
  );
}
