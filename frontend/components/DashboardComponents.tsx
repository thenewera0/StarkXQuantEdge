"use client";

import { useEffect, useRef, useState } from "react";
import {
  fetchPerformance,
  fetchSummary,
  fetchRecent,
  fetchLabHealth,
  fetchLabEvents,
  fetchScannerStatus,
  fetchByStrategy,
  fetchLiveTrades,
  fetchFlashStatus,
  fetchPaperBooks,
  fetchNsePaper,
  describeScanner,
  type RecentSignal,
} from "@/lib/api";
import { ArrowUpRight, ArrowDownRight, Box, TrendingUp, Zap, Target, Activity, Radar, Layers } from "lucide-react";

// Inline simple card component since we are bypassing the local UI kit for now
function Card({ children, className = "" }: { children: React.ReactNode, className?: string }) {
  return (
    <div className={`card ${className}`}>
      {children}
    </div>
  );
}

// ---------------------------------------------------------------- shared data plumbing
// Every Overview widget used to fetch ONCE on mount and never again, so trades kept closing while
// the page showed the numbers from whenever it was opened. Now each widget polls, and widgets
// asking for the same endpoint within a few seconds share one request.
const _inflight = new Map<string, { t: number; p: Promise<unknown> }>();
function shared<T>(key: string, fn: () => Promise<T>, ttlMs = 10_000): Promise<T> {
  const now = Date.now();
  const hit = _inflight.get(key);
  if (hit && now - hit.t < ttlMs) return hit.p as Promise<T>;
  const p = fn();
  _inflight.set(key, { t: now, p });
  p.catch(() => _inflight.delete(key));
  return p;
}

function usePolled<T>(key: string, fn: () => Promise<T>, everyMs = 30_000): T | null {
  const [data, setData] = useState<T | null>(null);
  const fnRef = useRef(fn);
  fnRef.current = fn;
  useEffect(() => {
    let alive = true;
    const run = () => shared(key, () => fnRef.current()).then((v) => { if (alive) setData(v); }).catch(() => { /* keep last good */ });
    run();
    const id = window.setInterval(run, everyMs);
    return () => { alive = false; window.clearInterval(id); };
  }, [key, everyMs]);
  return data;
}

const perfQ = () => fetchPerformance(1000);
const byStratQ = () => fetchByStrategy(1000);
const liveAllQ = () => fetchLiveTrades(1000, "all");
const summaryQ = () => fetchSummary(1000);

function usd(n: number | null | undefined, digits = 2): string {
  if (n == null || !Number.isFinite(n)) return "—";
  const s = n > 0 ? "+" : n < 0 ? "−" : "";
  return `${s}$${Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
}
function tone(n: number | null | undefined): string {
  if (n == null) return "text-white";
  return n > 0 ? "text-[var(--profit)]" : n < 0 ? "text-[var(--loss)]" : "text-white";
}
function ago(iso: string | null | undefined): string {
  if (!iso) return "never";
  const t = Date.parse(iso.replace(" ", "T"));
  if (!Number.isFinite(t)) return "—";
  const m = Math.max(0, (Date.now() - t) / 60000);
  if (m < 60) return `${Math.round(m)}m ago`;
  if (m < 60 * 48) return `${Math.round(m / 60)}h ago`;
  return `${Math.round(m / 1440)}d ago`;
}
function daysSince(iso: string | null | undefined): number | null {
  if (!iso) return null;
  const t = Date.parse(iso.replace(" ", "T"));
  return Number.isFinite(t) ? (Date.now() - t) / 86_400_000 : null;
}

function Metric({ icon, label, value, valueClass = "text-white", sub, subClass = "text-[var(--ink-muted)]", title }: {
  icon: React.ReactNode; label: string; value: string; valueClass?: string; sub: React.ReactNode; subClass?: string; title?: string;
}) {
  return (
    <Card className="relative overflow-hidden p-5">
      <div className="flex items-center gap-3 mb-3">
        <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-[#0066ff]/20 to-[#00d4ff]/20 border border-[#00d4ff]/20 text-[#00d4ff]">
          {icon}
        </div>
        <span className="text-xs font-medium text-slate-400">{label}</span>
      </div>
      <div className={`text-2xl font-bold tracking-tight tabular-nums mb-2 ${valueClass}`}>{value}</div>
      <div className={`text-[11px] leading-snug ${subClass}`} title={title}>{sub}</div>
    </Card>
  );
}

export function MetricCards() {
  const bs = usePolled("by-strategy", byStratQ);
  const live = usePolled("live-all", liveAllQ);
  const lab = usePolled("lab-health", fetchLabHealth);
  const flashSt = usePolled("flash-status", fetchFlashStatus, 60_000);
  const summary = usePolled("summary", summaryQ, 60_000);
  const scan = usePolled("scanner", fetchScannerStatus);

  const core = bs?.strategies?.["core"];
  const flash = bs?.strategies?.["flash (paper)"] ?? bs?.strategies?.["flash"];
  const size = bs?.trade_size_usd ?? null;
  const scanInfo = describeScanner(scan);
  const scanTone = scanInfo.tone === "bad" ? "text-[var(--loss)]" : scanInfo.tone === "warn" ? "text-amber-400" : "text-[var(--ink-muted)]";

  const coreOpen = live?.core_open ?? null;
  const flashOpen = live?.flash_open ?? null;
  const labOpen = lab?.openPositions ?? null;
  const allOpen = coreOpen != null && flashOpen != null && labOpen != null ? coreOpen + flashOpen + labOpen : null;
  const floating = live ? (live.open_pnl_usd ?? 0) + (live.paper_pnl_usd ?? 0) : null;

  const flashWeekUsd = flashSt?.stats && size != null ? flashSt.stats.pnl_frac * size : null;

  const rs = summary?.risk_state;
  const riskLabel = !rs ? "—" : rs.circuit_halted ? "Halted" : rs.drifting ? "Drifting" : "Normal";
  const riskClass = !rs ? "text-white" : rs.circuit_halted ? "text-[var(--loss)]" : rs.drifting ? "text-amber-400" : "text-[var(--profit)]";
  const hr = core?.hit_rate;

  return (
    <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
      <Metric icon={<Box size={18} />} label="Core P&L (paper)"
        value={usd(core?.realized_pnl_usd, 0)} valueClass={tone(core?.realized_pnl_usd)}
        sub={core ? `${core.trades} trades · last closed ${ago(core.last_closed_at)}` : "—"} />
      <Metric icon={<Zap size={18} />} label="Flash P&L (paper)"
        value={usd(flash?.realized_pnl_usd, 0)} valueClass={tone(flash?.realized_pnl_usd)}
        sub={flash ? `${flash.trades} trades · last ${flashSt?.window_days ?? 7}d ${usd(flashWeekUsd, 0)} on ${flashSt?.stats?.trades ?? "—"}` : "—"} />
      <Metric icon={<Target size={18} />} label="Open Positions (all books)"
        value={allOpen != null ? String(allOpen) : "—"}
        sub={<>core {coreOpen ?? "—"} · flash {flashOpen ?? "—"} · lab {labOpen ?? "—"}
          {floating != null && <> · floating <span className={tone(floating)}>{usd(floating)}</span></>}</>} />
      <Metric icon={<Radar size={18} />} label="Core Scanner"
        value={scanInfo.tone === "bad" ? "Error" : (scan?.last?.emitted ?? 0) > 0 ? "Signal" : scan?.last?.blocked ? "Blocked" : "Watching"}
        valueClass={scanInfo.tone === "bad" ? "text-[var(--loss)]" : scanInfo.tone === "warn" ? "text-amber-400" : "text-white"}
        sub={scanInfo.text} subClass={scanTone} title={scan?.last?.error_samples?.join(" | ") ?? ""} />
      <Metric icon={<Layers size={18} />} label="Open Lab Positions"
        value={labOpen != null ? String(labOpen) : "—"} valueClass="text-[#00E5A8]"
        sub={lab ? `${lab.variantsActive} Active Variants · feed ${Math.round(lab.feedLagSec / 60)}m behind` : "—"} />
      <Metric icon={<Activity size={18} />} label="Risk State"
        value={riskLabel} valueClass={riskClass}
        sub={<>Core win rate {hr != null ? `${(hr * 100).toFixed(1)}%` : "—"}{rs ? ` · size ×${rs.size_mult.toFixed(2)}` : ""}</>} />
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
  const perf = usePolled("performance", perfQ);
  const scan = usePolled("scanner", fetchScannerStatus);

  const total = perf?.combined?.total_pnl_usd ?? null;
  const lastClosed = perf?.ledger_status?.last_closed_at ?? null;
  const idleDays = daysSince(lastClosed);
  const scanInfo = describeScanner(scan);

  return (
    <Card className="col-span-full relative overflow-hidden p-0 h-[420px] flex flex-col group">
      <div className="absolute inset-0 bg-gradient-to-b from-[#0066ff]/5 to-transparent pointer-events-none" />

      <div className="p-8 pb-0 relative z-10">
        <div className="flex justify-between items-start gap-4">
          <div>
            <h3 className="text-xl font-medium text-white mb-6">Core Book — Equity Curve</h3>
            <div className="text-sm text-slate-400 mb-1">Total P&amp;L (realized + floating)</div>
            <div className={`text-4xl font-bold tracking-tight tabular-nums mb-2 ${tone(total)}`}>{usd(total)}</div>
            <div className="text-sm text-[var(--ink-muted)]">
              {perf?.combined ? `${perf.combined.closed_trades} closed trades · ${perf.ledger_status?.basis ?? ""}` : "—"}
            </div>
            {idleDays != null && idleDays > 3 && (
              <div className="mt-2 text-xs text-amber-400/90 max-w-xl">
                No core trade has closed in {Math.round(idleDays)} days, so this curve is flat. That is the core
                scanner finding no qualifying setup, not a frozen screen ({scanInfo.text}). Flash, Lab, the
                paper books and the NSE ledger trade separately — see “Every book” below.
              </div>
            )}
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
            className="flex shrink-0 items-center gap-2 rounded-xl border border-[rgba(0,102,255,0.3)] bg-[rgba(0,102,255,0.1)] px-4 py-2.5 text-sm font-semibold text-white transition-all hover:bg-[rgba(0,102,255,0.2)]"
          >
            Portfolio Analysis <ArrowUpRight size={16} />
          </button>
        </div>
      </div>

      {/* Real cumulative realized P&L, one point per closed trade (straight segments: no smoothing
          that would invent swings the ledger never had). */}
      <div className="flex-1 w-full relative mt-4">
        <EquityLine points={(perf?.equity_curve ?? []).map((p) => p.cum_pnl_usd)} />
      </div>
    </Card>
  );
}

const CLASS_LABEL: Record<string, string> = { crypto: "Crypto", forex: "Forex", commodities: "Commodities", indices: "Indices", rates: "Rates", nse: "NSE", stocks: "Stocks" };

export function AssetAllocation() {
  const perf = usePolled("performance", perfQ);
  const rows = perf?.per_symbol ?? null;

  const byClass = new Map<string, { trades: number; pnl: number }>();
  for (const s of rows ?? []) {
    const k = (s.market ?? "other").toLowerCase();
    const a = byClass.get(k) ?? { trades: 0, pnl: 0 };
    a.trades += s.trades;
    a.pnl += s.pnl_usd;
    byClass.set(k, a);
  }
  const total = [...byClass.values()].reduce((x, a) => x + a.trades, 0);
  const classes = [...byClass.entries()].sort((a, b) => b[1].trades - a[1].trades);
  const colors = ["#0066ff", "#00d4ff", "#00E5A8", "#FFB020", "#a78bfa", "#64748b"];
  let acc = 0;
  const stops = classes.map(([, a], i) => {
    const from = acc; acc += total ? (a.trades / total) * 100 : 0;
    return `${colors[i % colors.length]} ${from}% ${acc}%`;
  });

  return (
    <Card className="p-6 h-full flex flex-col">
      <div className="flex justify-between items-center mb-6">
        <h3 className="text-sm font-semibold text-white">Core Trades by Asset Class</h3>
      </div>
      {rows == null ? (
        <div className="flex-1 flex items-center justify-center text-sm text-[var(--ink-muted)]">—</div>
      ) : total === 0 ? (
        <div className="flex-1 flex items-center justify-center text-sm text-[var(--ink-muted)]">No closed trades yet</div>
      ) : (
        <div className="flex-1 flex items-center justify-between">
          <div className="relative h-40 w-40 flex-shrink-0">
            <div className="absolute inset-0 rounded-full" style={{ background: `conic-gradient(${stops.join(", ")})` }} />
            <div className="absolute inset-4 rounded-full bg-[rgba(16,20,35,1)] flex flex-col items-center justify-center">
              <span className="text-xl font-bold text-white">{total}</span>
              <span className="text-[10px] text-slate-400">Closed Trades</span>
            </div>
          </div>
          <div className="ml-6 flex-1 space-y-3">
            {classes.map(([k, a], i) => (
              <div key={k} className="flex items-center justify-between text-xs gap-2">
                <div className="flex items-center gap-2 text-slate-300">
                  <div className="w-2 h-2 rounded-full" style={{ background: colors[i % colors.length] }} />
                  {CLASS_LABEL[k] ?? k}
                </div>
                <div className="text-right">
                  <span className="font-semibold text-white">{Math.round((a.trades / total) * 100)}%</span>
                  <span className={`ml-2 tabular-nums ${tone(a.pnl)}`}>{usd(a.pnl, 0)}</span>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </Card>
  );
}

export function TopPerformers() {
  const perf = usePolled("performance", perfQ);
  const rows = perf?.per_symbol ?? null;
  const symbols = [...(rows ?? [])].sort((a, b) => b.pnl_usd - a.pnl_usd).slice(0, 4);

  return (
    <Card className="p-6 h-full flex flex-col">
      <div className="flex justify-between items-center mb-6">
        <h3 className="text-sm font-semibold text-white">Top Assets by P&amp;L (core)</h3>
      </div>

      <div className="flex-1 space-y-4">
        {rows == null ? (
          <div className="flex h-full items-center justify-center text-sm text-[var(--ink-muted)]">—</div>
        ) : symbols.length > 0 ? symbols.map((sym) => (
          <div key={sym.symbol} className="flex items-center justify-between">
            <div className="flex items-center gap-3">
              <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-white/5 border border-white/10 text-xs font-bold text-[#00d4ff]">
                {sym.symbol.slice(0, 3)}
              </div>
              <div>
                <div className="text-sm font-medium text-white">{sym.symbol}</div>
                <div className="text-xs text-[var(--ink-muted)]">{sym.wins} wins / {sym.trades} trades</div>
              </div>
            </div>
            <div className={`text-sm font-semibold tabular-nums ${tone(sym.pnl_usd)}`}>{usd(sym.pnl_usd)}</div>
          </div>
        )) : (
          <div className="flex h-full items-center justify-center text-sm text-[var(--ink-muted)]">No closed trades yet</div>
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


// Replaces the old "AI Insights" card, whose text ("Market conditions are volatile! Multi-agent
// debate indicates high conviction... raise allocations in BTC and SOL") was hard-coded and came
// from no model at all. This shows what each engine has actually done, from its own ledger.
export function EngineActivity() {
  const bs = usePolled("by-strategy", byStratQ);
  const live = usePolled("live-all", liveAllQ);
  const scan = usePolled("scanner", fetchScannerStatus);
  const events = usePolled("lab-events", () => fetchLabEvents(50), 60_000);
  const books = usePolled("paper-books", fetchPaperBooks, 300_000);
  const nse = usePolled("nse-paper", fetchNsePaper, 300_000);
  const lab = usePolled("lab-health", fetchLabHealth);
  const flashSt = usePolled("flash-status", fetchFlashStatus, 60_000);
  const summary = usePolled("summary", summaryQ, 60_000);

  const core = bs?.strategies?.["core"];
  const flash = bs?.strategies?.["flash (paper)"] ?? bs?.strategies?.["flash"];
  const lastLabTrade = (events ?? []).find((e) => e.kind === "FILL" || e.kind === "EXIT");
  const lastLabEval = (events ?? [])[0];
  const basket = books?.books?.["basket"];
  const nifty = nse?.indices?.["NIFTY"];
  const niftyState = nifty?.state ?? null;

  const week = summary?.week;
  const flashWeek = flashSt?.stats && bs?.trade_size_usd != null ? flashSt.stats.pnl_frac * bs.trade_size_usd : null;
  const basketPnl = basket ? basket.equity - basket.start_equity : null;
  const rows: { name: string; pnl: string; pnlTone: string; pnlNote: string; status: string; detail: string }[] = [
    {
      name: "Core scanner",
      pnl: usd(core?.realized_pnl_usd), pnlTone: tone(core?.realized_pnl_usd),
      pnlNote: week ? `this week ${usd(week.realized_pnl_usd)} on ${week.trades}` : "all time",
      status: core ? `${core.trades} trades · last closed ${ago(core.last_closed_at)}` : "—",
      detail: describeScanner(scan).text,
    },
    {
      name: "Flash bot (paper)",
      pnl: usd(flash?.realized_pnl_usd), pnlTone: tone(flash?.realized_pnl_usd),
      pnlNote: flashWeek != null ? `last ${flashSt?.window_days ?? 7}d ${usd(flashWeek)} on ${flashSt?.stats?.trades ?? "—"}` : "all time",
      status: flash ? `${flash.trades} trades · last closed ${ago(flash.last_closed_at)}` : "—",
      detail: live ? `${live.flash_open ?? 0} open now` : "—",
    },
    {
      name: "Lab ($10k sandbox per variant)",
      pnl: usd(lab?.realizedNetUsd), pnlTone: tone(lab?.realizedNetUsd),
      pnlNote: lab ? `${lab.closedTrades ?? 0} closed, net of costs` : "—",
      status: lab ? `${lab.openPositions} open · last exit ${ago(lab.lastExitAt ?? lastLabTrade?.ts ?? null)}` : "—",
      detail: lastLabEval ? `last evaluated ${ago(lastLabEval.ts)}` : "—",
    },
    {
      name: "Allocation paper books ($10k each)",
      pnl: usd(basketPnl), pnlTone: tone(basketPnl),
      pnlNote: basket ? `basket since ${basket.start}` : "—",
      status: books?.books
        ? Object.entries(books.books).map(([k, b]) => `${k} ${usd(b.equity - b.start_equity, 0)}`).join(" · ")
        : "first mark pending",
      detail: basket ? `last mark ${basket.curve[basket.curve.length - 1]?.date ?? "—"}` : "marks daily 00:40 UTC",
    },
    {
      name: "NSE index RSI(2)",
      pnl: nse ? `₹${nse.paper.net_pnl_inr.toLocaleString("en-IN")}` : "—", pnlTone: tone(nse?.paper.net_pnl_inr),
      pnlNote: "on ₹1L notional",
      status: nse ? `${nse.paper.open.length} open · ${nse.paper.closed_count} closed` : "—",
      detail: niftyState ? `NIFTY RSI(2) ${niftyState.rsi2} — enters below 10 in an uptrend` : "—",
    },
  ];

  return (
    <Card className="p-6 h-full flex flex-col">
      <div className="flex justify-between items-center mb-4">
        <h3 className="text-sm font-semibold text-white flex items-center gap-2">
          <TrendingUp size={16} className="text-[#00d4ff]" /> Every book — P&amp;L and status
        </h3>
        <span className="text-[10px] text-[var(--ink-muted)]">refreshes every 30s</span>
      </div>
      <div className="flex-1 space-y-3">
        {rows.map((r) => (
          <div key={r.name} className="border-b border-white/5 pb-2 last:border-0">
            <div className="flex items-baseline justify-between gap-2 text-xs">
              <span className="font-medium text-white">{r.name}</span>
              <span className={`font-semibold tabular-nums ${r.pnlTone}`}>{r.pnl}</span>
            </div>
            <div className="flex items-center justify-between gap-2 text-[11px] mt-0.5">
              <span className="text-slate-300">{r.status}</span>
              <span className="text-[var(--ink-muted)] text-right">{r.pnlNote}</span>
            </div>
            <div className="text-[11px] text-[var(--ink-muted)] mt-0.5">{r.detail}</div>
          </div>
        ))}
      </div>
    </Card>
  );
}
