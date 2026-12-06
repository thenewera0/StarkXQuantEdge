"use client";

import { useCallback, useEffect, useState } from "react";
import { describeScanner, fetchByStrategy, fetchLiveTrades, fetchPerformance, fetchScannerStatus, type ByStrategy, type Performance, type ScannerStatus } from "@/lib/api";
import { Card } from "./ui";
import { Wallet, Zap, ShieldCheck, Layers, ArrowUpRight } from "lucide-react";

function usd(n: number | null | undefined): string {
  if (n == null || !Number.isFinite(n)) return "—";
  const s = n > 0 ? "+" : n < 0 ? "−" : "";
  return `${s}$${Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}
function tone(n: number | null | undefined): string {
  if (n == null) return "text-slate-300";
  return n > 0 ? "text-[var(--profit)]" : n < 0 ? "text-[var(--loss)]" : "text-slate-300";
}

export function CombinedPnl({ refreshKey = 0 }: { refreshKey?: number }) {
  const [d, setD] = useState<ByStrategy | null>(null);
  const [perf, setPerf] = useState<Performance | null>(null);
  const [floating, setFloating] = useState<number | null>(null);
  const [scan, setScan] = useState<ScannerStatus | null>(null);

  const load = useCallback(async () => {
    try {
      const [s, lt, p] = await Promise.all([
        fetchByStrategy(1000),
        fetchLiveTrades(1000, "core").catch(() => null),
        fetchPerformance(1000).catch(() => null),
      ]);
      fetchScannerStatus().then(setScan).catch(() => setScan(null));
      setD(s);
      setPerf(p);
      if (lt?.open_pnl_usd != null) setFloating(lt.open_pnl_usd);
    } catch {
      /* keep last good */
    }
  }, []);

  useEffect(() => {
    load();
  }, [load, refreshKey]);

  useEffect(() => {
    const id = window.setInterval(load, 30000);
    return () => window.clearInterval(id);
  }, [load]);

  const core = d?.strategies?.["core"];
  const flash = d?.strategies?.["flash (paper)"] ?? d?.strategies?.["flash"];
  // Same definition as /performance and /summary (net return x $1,000 per trade). No literal
  // fallback: while loading or if the API is down this shows "—", never a made-up $0.00.
  const coreRealized = core?.realized_pnl_usd ?? perf?.combined?.realized_pnl_usd ?? null;
  const scanInfo = describeScanner(scan);
  const coreTotal = coreRealized != null && floating != null ? coreRealized + floating : coreRealized;
  const coreGrossMade = core?.gross_profit_usd ?? null;
  const coreGrossLost = core?.gross_loss_usd ?? null;
  const reconciled = perf?.ledger_status?.reconciled;

  return (
    <Card className="card-pad">
      <div className="mb-4 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Layers size={16} className="text-[var(--accent-bright)]" />
          <span className="text-sm font-semibold tracking-tight text-white">Strategy P&amp;L Breakdown</span>
        </div>
        <span className="text-[10.5px] uppercase tracking-wider text-slate-400 font-medium">Independent Accounts</span>
      </div>

      {/* Account 1: Core Virtual Account */}
      <div className="rounded-2xl border border-emerald-500/20 bg-gradient-to-br from-emerald-500/[0.06] to-transparent p-4">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <div className="flex h-6 w-6 items-center justify-center rounded-md bg-emerald-500/20 text-emerald-400">
              <Wallet size={12} />
            </div>
            <span className="text-xs font-semibold text-white">Core Capital Account</span>
          </div>
          <div className="flex items-center gap-1.5">
            <span className="inline-flex items-center gap-1 rounded bg-[#3B2A05] px-2 py-0.5 text-[10px] font-bold text-[#FFB020] border border-[#FFB020]/30">
              <ShieldCheck size={10} /> PAPER · VIRTUAL
            </span>
            {reconciled === true && (
              <span className="inline-flex items-center gap-1 rounded bg-emerald-500/15 px-2 py-0.5 text-[10px] font-bold text-emerald-400 border border-emerald-500/25"
                    title={`Per-trade sum matches the database total (delta ${usd(perf?.ledger_status?.delta_usd)})`}>
                Ledger-verified
              </span>
            )}
            {reconciled === false && (
              <span className="inline-flex items-center gap-1 rounded bg-rose-500/15 px-2 py-0.5 text-[10px] font-bold text-rose-400 border border-rose-500/25">
                Ledger mismatch {usd(perf?.ledger_status?.delta_usd)}
              </span>
            )}
          </div>
        </div>

        <div className={`mt-2 text-3xl font-bold tabular-nums ${tone(coreTotal)}`}>
          {usd(coreTotal)}
        </div>

        <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-400">
          <span>
            Realized:{" "}
            <span className={`font-semibold ${tone(coreRealized)}`}>
              {usd(coreRealized)}
            </span>
          </span>
          <span>
            Floating:{" "}
            <span className={`font-semibold ${tone(floating)}`}>
              {usd(floating)}
            </span>
          </span>
          <span>
            {core?.trades ?? 0} trades ·{" "}
            {core?.hit_rate != null ? `${(core.hit_rate * 100).toFixed(1)}%` : "—"} hit
          </span>
          {core?.profit_factor != null && (
            <span>
              PF: <span className={`font-semibold ${core.profit_factor >= 1 ? "text-emerald-400" : "text-[var(--loss)]"}`}>{core.profit_factor.toFixed(2)}x</span>
            </span>
          )}
        </div>

        {/* Section 7.1 notice under Core */}
        <div className={`mt-2 text-[11px] ${scanInfo.tone === "bad" ? "text-[var(--loss)]" : scanInfo.tone === "warn" ? "text-amber-400" : "text-slate-400"}`}
             title={scan?.last?.error_samples?.join(" | ") ?? ""}>
          Core scanner: {scanInfo.text}
        </div>

        {/* Core gross made vs lost (net return x $1,000 per trade) */}
        {coreGrossMade != null && coreGrossLost != null && (coreGrossMade > 0 || coreGrossLost < 0) && (
          <div className="mt-2.5 pt-2 border-t border-emerald-500/15 flex items-center justify-between text-[11px] text-slate-400">
            <span className="flex items-center gap-1">
              Made: <span className="font-bold text-emerald-400">{usd(coreGrossMade)}</span>
            </span>
            <span className="flex items-center gap-1">
              Lost: <span className="font-bold text-rose-400">{usd(coreGrossLost)}</span>
            </span>
            <span>
              Win/Loss: <span className="text-white font-medium">{core?.wins ?? 0}W / {core?.losses ?? 0}L</span>
            </span>
          </div>
        )}
      </div>

      {/* Account 2: Flash Paper Incubator (Strictly Separated) */}
      <div className="mt-3 rounded-xl border border-amber-500/20 bg-amber-500/[0.04] p-3.5">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <div className="flex h-6 w-6 items-center justify-center rounded-md bg-amber-500/20 text-amber-400">
              <Zap size={12} />
            </div>
            <div>
              <div className="text-xs font-semibold text-white">Flash Bot Incubator</div>
              <div className="text-[10px] text-slate-400">15m / 1h crypto scalper · paper sandbox · last close {flash?.last_closed_at ? new Date(flash.last_closed_at.replace(" ", "T")).toLocaleString() : "—"}</div>
            </div>
          </div>
          <span className="rounded bg-amber-500/15 px-2 py-0.5 text-[10px] font-bold text-amber-300 border border-amber-500/25">
            PAPER
          </span>
        </div>

        <div className="mt-2 flex items-center justify-between pt-1 border-t border-white/5">
          <div className="text-[11px] text-slate-400">
            {flash?.trades ?? 0} paper trades ·{" "}
            {flash?.hit_rate != null ? `${(flash.hit_rate * 100).toFixed(1)}%` : "—"} hit ·{" "}
            {flash?.profit_factor != null ? `PF ${flash.profit_factor.toFixed(2)}x` : ""}
          </div>
          <span className={`text-base font-bold tabular-nums ${tone(flash?.realized_pnl_usd)}`}>
            {usd(flash?.realized_pnl_usd)}
          </span>
        </div>

        {/* Flash Gross Made vs Lost summary */}
        {((flash?.gross_profit_usd ?? 0) > 0 || (flash?.gross_loss_usd ?? 0) < 0) && (
          <div className="mt-2 pt-2 border-t border-amber-500/15 flex items-center justify-between text-[11px] text-slate-400">
            <span className="flex items-center gap-1">
              Made: <span className="font-bold text-emerald-400">{usd(flash?.gross_profit_usd)}</span>
            </span>
            <span className="flex items-center gap-1">
              Lost: <span className="font-bold text-rose-400">{usd(flash?.gross_loss_usd)}</span>
            </span>
            <span>
              Win/Loss: <span className="text-white font-medium">{flash?.wins ?? 0}W / {flash?.losses ?? 0}L</span>
            </span>
          </div>
        )}
      </div>

      <p className="mt-3 text-[10.5px] leading-relaxed text-slate-400">
        Both accounts value every closed trade the same way: its net return (after fees and slippage) × $1,000. Flash is a separate paper sandbox and is never added to Core.
      </p>
    </Card>
  );
}
