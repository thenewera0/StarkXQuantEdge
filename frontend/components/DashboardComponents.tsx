"use client";

import { useEffect, useState, useRef } from "react";
import { 
  fetchPerformance, 
  fetchSummary, 
  fetchRecent, 
  fetchStats,
  fetchLabHealth,
  fetchScannerStatus,
  describeScanner,
  type ScannerStatus,
  type Performance, 
  type Summary, 
  type RecentSignal,
  type Stats,
  type LabHealth
} from "@/lib/api";
import { ArrowUpRight, ArrowDownRight, Sparkles, Box, TrendingUp, TrendingDown, Target, Activity, ArrowRightLeft } from "lucide-react";

// Inline simple card component since we are bypassing the local UI kit for now
function Card({ children, className = "" }: { children: React.ReactNode, className?: string }) {
  return (
    <div className={`card ${className}`}>
      {children}
    </div>
  );
}

export function MetricCards() {
  const [perf, setPerf] = useState<Performance | null>(null);
  const [summary, setSummary] = useState<Summary | null>(null);
  const [stats, setStats] = useState<Stats | null>(null);
  const [labHealth, setLabHealth] = useState<LabHealth | null>(null);
  const [scan, setScan] = useState<ScannerStatus | null>(null);
  
  useEffect(() => {
    fetchPerformance(1000).then(setPerf).catch(() => {});
    fetchSummary(1000).then(setSummary).catch(() => {});
    fetchStats().then(setStats).catch(() => {});
    fetchLabHealth().then(setLabHealth).catch(() => {});
    fetchScannerStatus().then(setScan).catch(() => {});
  }, []);

  const totalRealizedPnl = perf?.combined?.realized_pnl_usd || 0;
  const totalPnl = perf?.combined?.total_pnl_usd || 0;
  const activeSignals = perf?.combined?.open_trades || 0;
  
  // Same definition as the ledger card (dollar-positive trades), so the page shows ONE win rate.
  const hr = perf?.combined?.hit_rate ?? stats?.hit_rate ?? null;
  const hitRate = hr != null ? (hr * 100).toFixed(1) : "—";
  const scanInfo = describeScanner(scan);
  const scanTone = scanInfo.tone === "bad" ? "text-[var(--loss)]" : scanInfo.tone === "warn" ? "text-amber-400" : "text-[var(--ink-muted)]";
  const riskLabel = summary?.risk_state?.drifting ? "High Risk" : "Moderate";

  const labOpenPos = labHealth?.openPositions ?? "—";
  const labActiveVariants = labHealth?.variantsActive ?? "—";

  return (
    <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
      {/* 1. Realized Capital PnL */}
      <Card className="relative overflow-hidden p-5 hover:-translate-y-1 transition-transform cursor-pointer group">
        <div className="absolute -right-10 -top-10 h-32 w-32 rounded-full bg-[#0066ff] opacity-10 blur-2xl group-hover:opacity-20 transition-opacity" />
        <div className="flex items-center gap-3 mb-3">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-[#0066ff]/20 to-[#00d4ff]/20 border border-[#00d4ff]/20 text-[#00d4ff]">
            <Box size={18} fill="currentColor" className="opacity-80" />
          </div>
          <span className="text-xs font-medium text-slate-400">Core Realized PnL</span>
        </div>
        <div className="text-2xl font-bold tracking-tight text-white mb-2">{new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 }).format(totalRealizedPnl)}</div>
        <div className="flex items-center gap-1.5 text-[11px]">
          <span className="text-[#FFB020] font-semibold bg-[#3B2A05] px-1.5 py-0.5 rounded border border-[#FFB020]/25">PAPER · VIRTUAL</span>
        </div>
      </Card>

      {/* 2. Total Returns */}
      <Card className="relative overflow-hidden p-5 hover:-translate-y-1 transition-transform cursor-pointer group">
        <div className="absolute -right-10 -top-10 h-32 w-32 rounded-full bg-[#0066ff] opacity-10 blur-2xl group-hover:opacity-20 transition-opacity" />
        <div className="flex items-center gap-3 mb-3">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-[#0066ff]/20 to-[#00d4ff]/20 border border-[#00d4ff]/20 text-[#00d4ff]">
            <TrendingUp size={18} className="opacity-80" />
          </div>
          <span className="text-xs font-medium text-slate-400">Core Total PnL</span>
        </div>
        <div className="text-2xl font-bold tracking-tight text-white mb-2">{new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 }).format(totalPnl)}</div>
        <div className="flex items-center gap-1.5 text-[11px]">
          <span className="text-[#FFB020] font-semibold bg-[#3B2A05] px-1.5 py-0.5 rounded border border-[#FFB020]/25">PAPER · VIRTUAL</span>
        </div>
      </Card>

      {/* 3. Active Core Positions */}
      <Card className="relative overflow-hidden p-5 hover:-translate-y-1 transition-transform cursor-pointer group">
        <div className="absolute -right-10 -top-10 h-32 w-32 rounded-full bg-[#0066ff] opacity-10 blur-2xl group-hover:opacity-20 transition-opacity" />
        <div className="flex items-center gap-3 mb-3">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-[#0066ff]/20 to-[#00d4ff]/20 border border-[#00d4ff]/20 text-[#00d4ff]">
            <Target size={18} className="opacity-80" />
          </div>
          <span className="text-xs font-medium text-slate-400">Open Core Positions</span>
        </div>
        <div className="text-2xl font-bold tracking-tight text-white mb-2">{activeSignals}</div>
        <div className="flex items-center gap-1.5 text-[11px]">
          <span className={scanTone} title={scan?.last?.error_samples?.join(" | ") ?? ""}>{scanInfo.text}</span>
        </div>
      </Card>

      {/* 4. Section 7.1: Open Lab Positions */}
      <Card className="relative overflow-hidden p-5 hover:-translate-y-1 transition-transform cursor-pointer group">
        <div className="absolute -right-10 -top-10 h-32 w-32 rounded-full bg-[#00E5A8] opacity-10 blur-2xl group-hover:opacity-20 transition-opacity" />
        <div className="flex items-center gap-3 mb-3">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-[#00E5A8]/10 border border-[#00E5A8]/20 text-[#00E5A8]">
            <Target size={18} className="opacity-90" />
          </div>
          <span className="text-xs font-medium text-slate-400">Open Lab Positions</span>
        </div>
        <div className="text-2xl font-bold tracking-tight text-[#00E5A8] mb-2">{labOpenPos}</div>
        <div className="flex items-center gap-1.5 text-[11px]">
          <span className="text-[var(--ink-muted)]">Multi-strategy sandbox</span>
        </div>
      </Card>

      {/* 5. Section 7.1: Active Variants */}
      <Card className="relative overflow-hidden p-5 hover:-translate-y-1 transition-transform cursor-pointer group">
        <div className="absolute -right-10 -top-10 h-32 w-32 rounded-full bg-[#4DA3FF] opacity-10 blur-2xl group-hover:opacity-20 transition-opacity" />
        <div className="flex items-center gap-3 mb-3">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-[#4DA3FF]/10 border border-[#4DA3FF]/20 text-[#4DA3FF]">
            <Box size={18} className="opacity-90" />
          </div>
          <span className="text-xs font-medium text-slate-400">Active Variants</span>
        </div>
        <div className="text-2xl font-bold tracking-tight text-[#4DA3FF] mb-2">{labActiveVariants}</div>
        <div className="flex items-center gap-1.5 text-[11px]">
          <span className="text-[var(--ink-muted)]">T0–T3 evidence engine</span>
        </div>
      </Card>

      {/* 6. Risk Score */}
      <Card className="relative overflow-hidden p-5 hover:-translate-y-1 transition-transform cursor-pointer group flex flex-col justify-between">
        <div className="absolute -right-10 -top-10 h-32 w-32 rounded-full bg-[#0066ff] opacity-10 blur-2xl group-hover:opacity-20 transition-opacity" />
        <div className="flex items-center justify-between mb-3">
          <div className="flex items-center gap-2">
            <Activity size={14} className="text-amber-400" />
            <span className="text-xs font-medium text-slate-400">Risk Score</span>
          </div>
        </div>
        
        <div className="flex items-end justify-between">
          <div>
            <div className="text-xl font-bold tracking-tight text-white mb-1">{riskLabel}</div>
            <div className="text-[11px] text-[var(--ink-muted)]">Win Rate: <span className="text-slate-300">{hitRate}{hitRate !== "—" ? "%" : ""}</span></div>
          </div>
          
          <div className="relative h-11 w-11 rounded-full border-4 border-white/5 flex items-center justify-center">
             <div className="absolute inset-0 rounded-full border-4 border-[#0066ff] border-t-transparent border-r-transparent rotate-45 opacity-80" />
             <div className="absolute inset-0 rounded-full border-4 border-[#00d4ff] border-b-transparent border-l-transparent -rotate-45 blur-[2px] opacity-60" />
          </div>
        </div>
      </Card>
    </div>
  );
}

function EquityLine({ points }: { points: number[] }) {
  if (points.length < 2) {
    return (
      <div className="absolute inset-0 flex items-center justify-center text-sm text-slate-500">
        No closed trades yet
      </div>
    );
  }
  const W = 1000, H = 200, PAD = 12;
  const lo = Math.min(0, ...points), hi = Math.max(0, ...points);
  const span = hi - lo || 1;
  const x = (i: number) => (i / (points.length - 1)) * W;
  const y = (v: number) => PAD + (1 - (v - lo) / span) * (H - 2 * PAD);
  const line = points.map((v, i) => `${i ? "L" : "M"} ${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join(" ");
  const last = points[points.length - 1];
  const color = last >= 0 ? "#00E5A8" : "#FF4D6A";
  return (
    <div className="absolute inset-0 flex items-end">
      <svg width="100%" height="100%" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img"
           aria-label={`Cumulative realized P&L over ${points.length - 1} trades, now ${last.toFixed(2)} USD`}>
        <defs>
          <linearGradient id="eqfill" x1="0%" y1="0%" x2="0%" y2="100%">
            <stop offset="0%" stopColor={color} stopOpacity="0.25" />
            <stop offset="100%" stopColor={color} stopOpacity="0.01" />
          </linearGradient>
        </defs>
        <line x1="0" x2={W} y1={y(0)} y2={y(0)} stroke="rgba(148,163,184,0.35)" strokeDasharray="6 6"
              vectorEffect="non-scaling-stroke" />
        <path d={`${line} L ${W} ${y(0)} L 0 ${y(0)} Z`} fill="url(#eqfill)" />
        <path d={line} fill="none" stroke={color} strokeWidth="2" vectorEffect="non-scaling-stroke" />
      </svg>
    </div>
  );
}

export function PortfolioOverview() {
  const [perf, setPerf] = useState<Performance | null>(null);
  
  useEffect(() => {
    fetchPerformance(1000).then(setPerf).catch(() => {});
  }, []);

  const overviewTotal = perf?.combined?.total_pnl_usd || 0;

  return (
    <Card className="col-span-full relative overflow-hidden p-0 h-[420px] flex flex-col group">
      <div className="absolute inset-0 bg-gradient-to-b from-[#0066ff]/5 to-transparent pointer-events-none" />
      
      <div className="p-8 pb-0 relative z-10">
        <div className="flex justify-between items-start">
          <div>
            <h3 className="text-xl font-medium text-white mb-6">Portfolio Overview</h3>
            <div className="text-sm text-slate-400 mb-1">Total PnL</div>
            <div className="text-4xl font-bold tracking-tight text-white mb-2 text-glow">
              {new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 2 }).format(overviewTotal)}
            </div>
            <div className="flex items-center gap-1.5 text-sm">
              <span className="text-[var(--ink-muted)]">All-time trading history</span>
            </div>
          </div>
          <button 
            onClick={() => {
              if (typeof window !== "undefined") {
                window.dispatchEvent(new CustomEvent("starkx_tab_change", { detail: "analytics" }));
                const url = new URL(window.location.href);
                url.pathname = "/";
                url.searchParams.set("tab", "analytics");
                url.hash = "analytics";
                window.history.pushState({}, "", url.toString());
              }
            }}
            className="flex items-center gap-2 rounded-xl border border-[rgba(0,102,255,0.3)] bg-[rgba(0,102,255,0.1)] px-4 py-2.5 text-sm font-semibold text-white transition-all hover:bg-[rgba(0,102,255,0.2)]"
          >
            Portfolio Analysis <ArrowUpRight size={16} />
          </button>
        </div>
      </div>
      
      {/* Real cumulative realized P&L, one point per closed trade (straight segments: no smoothing
          that would invent swings the ledger never had). */}
      <div className="flex-1 w-full relative mt-4">
         <EquityLine points={(perf?.equity_curve ?? []).map((p) => p.cum_pnl_usd)} />
         {/* Custom Floating Label */}
         <div className="absolute right-12 top-6 rounded-lg border border-[rgba(0,212,255,0.3)] bg-[#090b14]/80 px-3 py-1.5 text-sm font-semibold text-[#00d4ff] backdrop-blur-md shadow-[0_0_10px_rgba(0,212,255,0.2)]">
            {new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 }).format(overviewTotal)}
         </div>
      </div>
    </Card>
  );
}

export function AssetAllocation() {
  const [perf, setPerf] = useState<Performance | null>(null);
  useEffect(() => { fetchPerformance(1000).then(setPerf).catch(() => {}); }, []);

  const totalTrades = perf?.combined?.closed_trades || 1;
  const cryptoTrades = perf?.per_symbol?.filter(s => !s.symbol.includes("/")).reduce((sum, s) => sum + s.trades, 0) || 0;
  const forexTrades = perf?.per_symbol?.filter(s => s.symbol.includes("/")).reduce((sum, s) => sum + s.trades, 0) || 0;
  
  const cryptoPct = Math.round((cryptoTrades / totalTrades) * 100) || 0;
  const forexPct = Math.round((forexTrades / totalTrades) * 100) || 0;
  const otherPct = 100 - cryptoPct - forexPct;

  return (
    <Card className="p-6 h-full flex flex-col">
      <div className="flex justify-between items-center mb-6">
        <h3 className="text-sm font-semibold text-white">Asset Allocation</h3>
      </div>
      
      <div className="flex-1 flex items-center justify-between">
        {/* CSS Donut Chart */}
        <div className="relative h-40 w-40 flex-shrink-0">
          <div 
            className="absolute inset-0 rounded-full"
            style={{
              background: `conic-gradient(
                #0066ff 0% ${cryptoPct}%, 
                #00d4ff ${cryptoPct}% ${cryptoPct + forexPct}%, 
                #1e293b ${cryptoPct + forexPct}% 100%
              )`
            }}
          />
          <div className="absolute inset-4 rounded-full bg-[rgba(16,20,35,1)] flex flex-col items-center justify-center backdrop-blur-3xl shadow-[inset_0_0_10px_rgba(0,0,0,0.5)]">
            <span className="text-xl font-bold text-white">{cryptoTrades + forexTrades}</span>
            <span className="text-[10px] text-slate-400">Total Trades</span>
          </div>
        </div>
        
        <div className="ml-6 flex-1 space-y-4">
          <div className="flex items-center justify-between text-xs">
            <div className="flex items-center gap-2 text-slate-300"><div className="w-2 h-2 rounded-full bg-[#0066ff]"/> Crypto</div>
            <div className="font-semibold text-white">{cryptoPct}%</div>
          </div>
          <div className="flex items-center justify-between text-xs">
            <div className="flex items-center gap-2 text-slate-300"><div className="w-2 h-2 rounded-full bg-[#00d4ff]"/> Forex</div>
            <div className="font-semibold text-white">{forexPct}%</div>
          </div>
          <div className="flex items-center justify-between text-xs">
            <div className="flex items-center gap-2 text-slate-300"><div className="w-2 h-2 rounded-full bg-slate-700"/> Other</div>
            <div className="font-semibold text-white">{otherPct}%</div>
          </div>
        </div>
      </div>
      
      <button className="mt-4 text-xs text-[#00d4ff] hover:text-white transition-colors text-left font-medium">View Details &rarr;</button>
    </Card>
  );
}

export function TopPerformers() {
  const [perf, setPerf] = useState<Performance | null>(null);
  useEffect(() => { fetchPerformance(1000).then(setPerf).catch(() => {}); }, []);

  const symbols = perf?.per_symbol?.sort((a, b) => b.pnl_usd - a.pnl_usd).slice(0, 4) || [];

  return (
    <Card className="p-6 h-full flex flex-col">
      <div className="flex justify-between items-center mb-6">
        <h3 className="text-sm font-semibold text-white">Top Performing Assets</h3>
        <button className="text-xs text-[#00d4ff] hover:text-white">View All</button>
      </div>
      
      <div className="flex-1 space-y-4">
        {symbols.length > 0 ? symbols.map((sym, i) => (
          <div key={i} className="flex items-center justify-between">
            <div className="flex items-center gap-3">
              <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-white/5 border border-white/10 text-xs font-bold text-[#00d4ff]">
                {sym.symbol.slice(0, 3)}
              </div>
              <div>
                <div className="text-sm font-medium text-white">{sym.symbol}</div>
                <div className="text-xs text-[var(--ink-muted)]">{sym.wins} wins / {sym.trades} trades</div>
              </div>
            </div>
            <div className="text-sm font-semibold text-emerald-400">
              +{((sym.wins / (sym.trades || 1)) * 100).toFixed(1)}%
            </div>
          </div>
        )) : (
          <div className="flex h-full items-center justify-center text-sm text-[var(--ink-muted)]">No data available</div>
        )}
      </div>
    </Card>
  );
}

export function RecentTransactions() {
  const [recent, setRecent] = useState<RecentSignal[]>([]);
  useEffect(() => { fetchRecent(4).then(setRecent).catch(() => {}); }, []);

  return (
    <Card className="p-6 h-full flex flex-col">
      <div className="flex justify-between items-center mb-6">
        <h3 className="text-sm font-semibold text-white">Recent Signals</h3>
        <button className="text-xs text-[#00d4ff] hover:text-white">View All</button>
      </div>
      
      <div className="flex-1 space-y-4">
        {recent.map((s, i) => {
          const isBuy = s.label.includes("Buy");
          const isFlat = !isBuy && !s.label.includes("Sell");
          
          return (
            <div key={i} className="flex items-center justify-between">
              <div className="flex items-center gap-3">
                <div className={`flex h-8 w-8 items-center justify-center rounded-full border ${
                  isBuy ? "bg-[var(--profit-dim)]0/10 border-emerald-500/20 text-emerald-400" : 
                  isFlat ? "bg-[var(--surface-raised)]0/10 border-slate-500/20 text-slate-400" : 
                  "bg-[var(--loss-dim)]0/10 border-rose-500/20 text-rose-400"
                }`}>
                  {isBuy ? <ArrowDownRight size={14} /> : <ArrowUpRight size={14} />}
                </div>
                <div>
                  <div className="text-sm font-medium text-white">{s.symbol}</div>
                  <div className="text-xs text-[var(--ink-muted)]">{s.label} ({s.interval})</div>
                </div>
              </div>
              <div className="text-right">
                <div className={`text-sm font-semibold ${s.pnl && s.pnl > 0 ? "text-emerald-400" : s.pnl && s.pnl < 0 ? "text-rose-400" : "text-white"}`}>
                  {s.pnl ? `${s.pnl > 0 ? "+" : ""}${(s.pnl * 100).toFixed(2)}%` : s.result ? s.result : "Open"}
                </div>
                <div className="text-[10px] text-[var(--ink-muted)]">{new Date(s.as_of).toLocaleDateString()}</div>
              </div>
            </div>
          )
        })}
      </div>
    </Card>
  );
}

export function AIInsightsWidget() {
  return (
    <Card className="relative overflow-hidden p-6 h-full flex flex-col group border-[rgba(0,102,255,0.3)]">
      {/* Orb background */}
      <div className="absolute right-0 bottom-0 h-64 w-64 translate-x-1/4 translate-y-1/4 rounded-full bg-gradient-to-br from-[#0066ff] to-[#00d4ff] opacity-20 blur-3xl group-hover:opacity-30 transition-opacity mix-blend-screen" />
      <div className="absolute right-0 bottom-0 h-32 w-32 translate-x-1/8 translate-y-1/8 rounded-full bg-[#00d4ff] opacity-20 blur-2xl group-hover:opacity-40 transition-opacity mix-blend-screen" />
      
      <div className="relative z-10 flex-1">
        <h3 className="text-lg font-bold text-white mb-4 flex items-center gap-2">
          <Sparkles size={18} className="text-[#00d4ff]" /> AI Insights
        </h3>
        
        <p className="text-sm font-medium text-white mb-2">Market conditions are volatile! 🚀</p>
        <p className="text-xs text-slate-300 leading-relaxed max-w-[85%]">
          Multi-agent debate indicates high conviction in trend-following setups on Crypto majors. 
          Consider raising allocations in BTC and SOL based on positive expected value projections.
        </p>
      </div>
      
      <button className="relative z-10 mt-6 flex items-center gap-2 w-max rounded-lg border border-[rgba(0,212,255,0.3)] bg-[rgba(0,212,255,0.1)] px-4 py-2 text-xs font-semibold text-[#00d4ff] transition-all hover:bg-[rgba(0,212,255,0.2)] hover:text-white">
        View Full Debate <ArrowRightLeft size={14} />
      </button>
    </Card>
  );
}
