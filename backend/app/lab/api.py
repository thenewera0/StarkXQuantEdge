"""StarkX LAB: REST API Endpoints.

Typed Pydantic Responses matching Section 7.2 & 7.3 specifications:
- GET /lab/leaderboard -> List[VariantRow]
- GET /lab/positions   -> List[OpenPaperPosition]
- GET /lab/events      -> List[LabEventResponse]
- GET /lab/health      -> LabHealth
- GET /lab/equity      -> List[EquityPoint]
- GET /lab/portfolio   -> LabPortfolioResponse
- GET /lab/tax         -> List[LabTaxScenarioRow]
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Dict, List, Literal, Optional
from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from app.lab.engine import LabEngine
from app.lab.models import LabEvent, LabPosition


router = APIRouter(prefix="/lab", tags=["starkx-lab"])
_engine_singleton: Optional[LabEngine] = None


def get_engine() -> LabEngine:
    """Created on first use, not at import: in production the Lab lives in Postgres, and a database
    hiccup at import time must not stop the whole API from booting."""
    global _engine_singleton
    if _engine_singleton is None:
        eng = LabEngine()
        eng.seed_12m_backfill()  # now only purges the old synthetic trades
        _engine_singleton = eng
    return _engine_singleton


class _EngineProxy:
    def __getattr__(self, name):
        return getattr(get_engine(), name)


_engine = _EngineProxy()


class EvidenceProgress(BaseModel):
    trades: int
    days: int
    targetTrades: int
    targetDays: int


class TaxYears(BaseModel):
    a: float  # Scenario A (31.2% flat VDA, zero loss offset)
    b: float  # Scenario B (31.2% VDA, gains & losses netted, identical to v2)


class VariantRow(BaseModel):
    strategyId: str
    variantId: str
    timeframe: Literal["5m", "15m", "30m", "1h", "4h", "1d"]
    direction: Literal["long", "short", "both"]
    tier: Literal["T0", "T1", "T2", "T3"]
    status: Literal["active", "paused", "retired"]
    nTrades: int
    activeDays: int
    meanNetR: float
    ciLow: float
    ciHigh: float
    profitFactor: float
    maxDdPct: float
    vsControlR: float
    vsControlCiLow: float
    afterTaxUsdPerYearAt1k: TaxYears
    weightPct: float
    takerMeanR: float
    makerMeanR: float
    evidenceProgress: EvidenceProgress


class OpenPaperPosition(BaseModel):
    positionId: str
    variantId: str
    symbol: str
    side: Literal["long", "short"]
    entry: float
    stop: float
    target: Optional[float]
    unrealizedR: float
    ageBars: int
    entryMode: Literal["taker", "maker"]
    warmStart: bool = False


class LabEventResponse(BaseModel):
    ts: str
    kind: Literal[
        "SIGNAL",
        "FILL",
        "EXIT",
        "PAUSE",
        "RETIRE",
        "SPAWN",
        "SWAP",
        "TIER_UP",
        "REJECTED_GEOMETRY",
        "FEED_STALE",
        "RECONCILIATION_BREAK",
        "JOB_FAILURE",
    ]
    variantId: Optional[str]
    message: str


class LabHealth(BaseModel):
    feedLagSec: int
    ledgerReconciled: bool
    deltaUsd: float
    openPositions: int
    closedTrades: int = 0
    realizedNetUsd: float = 0.0
    lastExitAt: Optional[str] = None
    variantsActive: int
    trialsRegistered: int
    expectedFalsePositives: float


class EquityPoint(BaseModel):
    t: str
    variant: float
    control: float
    cashAfterTax: float


class LabPortfolioResponse(BaseModel):
    asOf: str
    totalEquityUsd: float
    activeVariantsCount: int
    betaAdjustedBtcExposure: float
    exposureCap: float
    weights: Dict[str, float]
    status: str


class LabTaxScenarioRow(BaseModel):
    scenario: Literal["A", "B", "C"]
    name: str
    grossGainUsd: float
    grossLossUsd: float
    tdsDeductedUsd: float
    cessUsd: float
    totalTaxUsd: float
    netProfitAfterTaxUsd: float
    effectiveTaxRatePct: float
    disclaimer: str


@router.get("/leaderboard", response_model=List[VariantRow])
def get_leaderboard() -> List[VariantRow]:
    """Sortable leaderboard containing statistical metrics across all variants."""
    variants = _engine.storage.get_all_variants()
    rows = []

    for v in variants:
        vid = v["variant_id"]
        tier = v["tier"]
        # Live from the closed-trade ledger, not the per-variant totals the daily 00:20 job stores:
        # those lagged by up to a day (11 trades shown while 13 had closed).
        from app.lab.engine import net_trade_stats
        live_trades = _engine.storage.get_variant_trades(vid, forward_only=True)
        live = net_trade_stats([dict(t) for t in live_trades])
        n_trades = live["n_trades"]
        active_days = live["active_days"]

        # Target thresholds for next tier progression
        if tier == "T0":
            target_t, target_d = 30, 20
        elif tier == "T1":
            target_t, target_d = 100, 40
        else:
            target_t, target_d = 120, 120

        # After-tax USD per year at $1k, from this variant's ACTUAL closed forward trades.
        # (Previously invented: wins = 1.5 x mean R, losses a constant 0.5R, >= 12 trades/yr, which
        # showed -$15/yr for variants that had never traded.) Lab books are $10k; scale by 1/10.
        trades = _engine.storage.get_variant_trades(vid, forward_only=True)
        nets = []
        for t in trades:
            costs = sum(float(t.get(k) or 0.0) for k in
                        ("fee_paid_usd", "gst_paid_usd", "slippage_usd", "funding_paid_usd"))
            nets.append((float(t.get("realized_pnl_usd") or 0.0) - costs) / 10.0)
        if nets:
            days_seen = sorted(str(t["entry_time"])[:10] for t in trades)
            span = max(1, (datetime.strptime(days_seen[-1], "%Y-%m-%d") -
                           datetime.strptime(days_seen[0], "%Y-%m-%d")).days + 1)
            ann = 365.0 / max(span, 30)   # never annualise less than a month of evidence
            wins = sum(x for x in nets if x > 0)
            total = sum(nets)
            net_a = (total - 0.312 * wins) * ann          # Scenario A: losses not set off
            net_b = (total - 0.312 * max(0.0, total)) * ann  # Scenario B: netted
        else:
            net_a = net_b = 0.0

        rows.append(VariantRow(
            strategyId=v["strategy_id"],
            variantId=vid,
            timeframe=v["timeframe"],
            direction=v["direction"],
            tier=tier,
            status=v["status"],
            nTrades=n_trades,
            activeDays=active_days,
            meanNetR=round(live["mean_net_r"], 4),
            ciLow=v["ci_low"],
            ciHigh=v["ci_high"],
            profitFactor=round(live["profit_factor"], 2),
            maxDdPct=live["max_dd_pct"],
            vsControlR=v["vs_control_r"],
            vsControlCiLow=v["vs_control_ci_low"],
            afterTaxUsdPerYearAt1k=TaxYears(a=round(net_a, 2), b=round(net_b, 2)),
            weightPct=round(v["weight_pct"] * 100.0, 2),
            takerMeanR=round(v["mean_net_r"], 4),
            # No maker twin is tracked live (it used to be shown as taker + 0.05R, an invented edge).
            makerMeanR=round(v["mean_net_r"], 4),
            evidenceProgress=EvidenceProgress(
                trades=n_trades,
                days=active_days,
                targetTrades=target_t,
                targetDays=target_d,
            ),
        ))

    # Sort primarily by tier desc, then meanNetR desc
    tier_rank = {"T3": 4, "T2": 3, "T1": 2, "T0": 1}
    rows.sort(key=lambda r: (tier_rank.get(r.tier, 0), r.meanNetR), reverse=True)
    return rows


@router.get("/positions", response_model=List[OpenPaperPosition])
def get_positions(variantId: Optional[str] = Query(default=None)) -> List[OpenPaperPosition]:
    """Live open paper positions polled every 5 seconds."""
    vid = variantId if isinstance(variantId, str) else None
    positions = _engine.storage.get_open_positions(variant_id=vid)
    return [
        OpenPaperPosition(
            positionId=p["position_id"],
            variantId=p["variant_id"],
            symbol=p["symbol"],
            side=p["side"],
            entry=p["entry_price"],
            stop=p["trailing_stop"] if p["trailing_stop"] is not None else p["initial_stop"],
            target=p["target_price"],
            unrealizedR=p["unrealized_r"],
            ageBars=p["age_bars"],
            entryMode=p["entry_mode"],
            warmStart=bool(p.get("warm_start", False)),
        )
        for p in positions
    ]


@router.get("/events", response_model=List[LabEventResponse])
def get_events(limit: int = Query(default=50, ge=1, le=200)) -> List[LabEventResponse]:
    """Audit stream of lab events."""
    events = _engine.storage.get_events(limit=limit)
    return [
        LabEventResponse(
            ts=e["ts"],
            kind=e["kind"],
            variantId=e["variant_id"],
            message=e["message"],
        )
        for e in events
    ]


@router.get("/health", response_model=LabHealth)
def get_health() -> LabHealth:
    """Lab health, reconciliation, and feed telemetry."""
    return LabHealth(**_engine.get_health())


@router.get("/equity", response_model=List[EquityPoint])
def get_equity(variantId: str = Query(...)) -> List[EquityPoint]:
    """Equity curve points for a variant versus random-entry control and after-tax cash."""
    points = _engine.storage.get_equity_series(variant_id=variantId)
    if not points:
        # Generate baseline point if brand new
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        return [
            EquityPoint(t=today, variant=10000.0, control=10000.0, cashAfterTax=10000.0)
        ]
    return [EquityPoint(**pt) for pt in points]


@router.get("/portfolio", response_model=LabPortfolioResponse)
def get_portfolio() -> LabPortfolioResponse:
    """Aggregated virtual risk share portfolio and BTC-beta exposure."""
    variants = _engine.storage.get_all_variants()
    active = [v for v in variants if v["status"] == "active"]
    total_eq = sum(v["equity_usd"] for v in variants)
    weights = {v["variant_id"]: v["weight_pct"] for v in active}

    # Beta-adjusted exposure
    btc_beta = 0.85
    gross_exposure = sum(w * (1.0 if v["direction"] == "long" else (-1.0 if v["direction"] == "short" else 0.0)) for v, w in zip(active, weights.values()))
    beta_adjusted = round(abs(gross_exposure * btc_beta), 2)

    return LabPortfolioResponse(
        asOf=datetime.now(timezone.utc).isoformat(),
        totalEquityUsd=round(total_eq, 2),
        activeVariantsCount=len(active),
        betaAdjustedBtcExposure=beta_adjusted,
        exposureCap=2.0,
        weights=weights,
        status="OPERATIONAL" if beta_adjusted <= 2.0 else "EXPOSURE_LIMITED",
    )


@router.get("/tax", response_model=List[LabTaxScenarioRow])
def get_tax(include_nse: bool = Query(default=True)) -> List[LabTaxScenarioRow]:
    """Statutory Indian tax assessment (Scenarios A, B, and C). Not tax advice."""
    disclaimer_crypto = "Not tax advice; consult a Chartered Accountant. Illustrative statutory scenarios under Section 115BBH (Scenario A: No Loss Offset vs Scenario B: Netted at 31.2%)."
    disclaimer_nse = "Not tax advice; consult a Chartered Accountant. Illustrative statutory comparison under Section 43(5) non-speculative business income with loss carry-forward up to 8 financial years and full expense deductions."

    # Calculate portfolio-wide gains and losses
    positions = _engine.storage.get_all_variants()
    gains = sum(max(0.0, (v["equity_usd"] - 10000.0)) for v in positions)
    losses = sum(max(0.0, (10000.0 - v["equity_usd"])) for v in positions)
    net_pnl = gains - losses

    # Scenario A: 30% flat tax on gains + 1% TDS + 4% cess = 31.2% without loss offset
    tds_a = gains * 0.01
    cess_a = gains * 0.30 * 0.04
    tax_a = (gains * 0.30) + cess_a
    net_a = net_pnl - tax_a

    # Scenario B: 31.2% on gains & losses netted (identical to v2)
    if net_pnl > 0.0:
        tax_b = net_pnl * 0.312
        cess_b = (net_pnl * 0.30) * 0.04
        net_b = net_pnl - tax_b
        eff_rate_b = 31.2
    else:
        tax_b = 0.0
        cess_b = 0.0
        net_b = net_pnl
        eff_rate_b = 0.0

    # Scenario C: Section 43(5) NSE F&O Business Income (100% loss offset + deductible trading friction)
    est_expenses = (gains + losses) * 0.0008  # ~8 bps avg statutory friction (brokerage, STT, turnover, GST)
    taxable_c = max(0.0, net_pnl - est_expenses)
    tax_c = taxable_c * 0.30 * 1.04   # 30% slab + 4% health & education cess (cess was shown but not charged)
    net_c = net_pnl - tax_c - est_expenses
    eff_rate_c = round((tax_c / max(net_pnl, 1e-4)) * 100.0, 2) if net_pnl > 0 else 0.0

    rows = [
        LabTaxScenarioRow(
            scenario="A",
            name="Section 115BBH Flat VDA Regime (31.2% on Gains, Zero Loss Offset, 1% TDS)",
            grossGainUsd=round(gains, 2),
            grossLossUsd=round(losses, 2),
            tdsDeductedUsd=round(tds_a, 2),
            cessUsd=round(cess_a, 2),
            totalTaxUsd=round(tax_a, 2),
            netProfitAfterTaxUsd=round(net_a, 2),
            effectiveTaxRatePct=round((tax_a / max(net_pnl, 1e-4)) * 100.0, 2) if gains > losses else 0.0,
            disclaimer=disclaimer_crypto,
        ),
        LabTaxScenarioRow(
            scenario="B",
            name="Section 115BBH Netting Treatment (31.2% on Net Gains, Full Loss Offset, Identical to v2)",
            grossGainUsd=round(gains, 2),
            grossLossUsd=round(losses, 2),
            tdsDeductedUsd=0.0,
            cessUsd=round(cess_b, 2),
            totalTaxUsd=round(tax_b, 2),
            netProfitAfterTaxUsd=round(net_b, 2),
            effectiveTaxRatePct=eff_rate_b,
            disclaimer=disclaimer_crypto,
        ),
    ]

    if include_nse:
        rows.append(
            LabTaxScenarioRow(
                scenario="C",
                name="Section 43(5) NSE F&O Regime (30% Netted, 100% Loss Offset & Expense Deduction)",
                grossGainUsd=round(gains, 2),
                grossLossUsd=round(losses, 2),
                tdsDeductedUsd=0.0,
                cessUsd=round(taxable_c * 0.30 * 0.04, 2),
                totalTaxUsd=round(tax_c, 2),
                netProfitAfterTaxUsd=round(net_c, 2),
                effectiveTaxRatePct=eff_rate_c,
                disclaimer=disclaimer_nse,
            )
        )

    return rows
