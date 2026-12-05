"""StarkX QuantEdge v2: REST API Endpoints.

Typed Pydantic Responses matching Section 8 specification:
- GET /v2/snapshot -> PortfolioSnapshot
- GET /v2/targets -> List[TargetPosition]
- GET /v2/sleeves -> List[SleeveStatus]
- GET /v2/tax -> List[TaxScenarioRow]
- GET /v2/promotion -> SleevePromotionResponse
- GET /v2/benchmarks -> List[BenchmarkPoint]
- GET /v2/tax/ca-export -> Plaintext CA CSV
- POST /v2/kill -> Emergency HMAC kill switch
"""

from __future__ import annotations

import hmac
import hashlib
from datetime import datetime, timezone
from typing import List, Literal, Optional
from fastapi import APIRouter, HTTPException, Header, Response
from pydantic import BaseModel, Field

from app.v2.config import settings_v2
from app.v2.tax import MANDATORY_TAX_DISCLAIMER, TaxLedger, get_financial_year
from app.v2.allocator import DrawdownGovernor, reconcile_ledger
from app.v2.sleeve_trend import evaluate_sleeve_trend
from app.v2.sleeve_carry import evaluate_carry_sleeve
from app.v2.promotion import (
    Stage,
    evaluate_sleeve_t_stage_a_to_b,
    evaluate_sleeve_c_stage_a_to_b,
    verify_hmac_kill_switch,
)
from app.v2.data import get_daily_asset

router = APIRouter(prefix="/v2", tags=["v2-portfolio"])


class SleeveStatus(BaseModel):
    sleeve: Literal["trend", "carry"]
    stage: Stage
    allocationPct: float
    economic: bool
    reason: str
    netPctYtd: float
    drawdownPct: float


class TargetPosition(BaseModel):
    asset: str
    signal: float
    volPct: float
    targetWeight: float
    currentWeight: float
    action: Literal["HOLD", "BUY", "SELL"]
    estTaxCostUsd: float


class PortfolioSnapshot(BaseModel):
    asOf: str
    equityUsd: float
    cashPct: float
    grossExposurePct: float
    volTargetPct: float
    realizedVolPct: float
    drawdownPct: float
    governor: Literal["NORMAL", "HALVED", "CASH"]
    ledgerReconciled: bool
    deltaUsd: float
    # "model_only": v2 computes targets but holds nothing, so exposure/P&L are genuinely zero.
    mode: str = "model_only"
    modelGrossPct: float = 0.0
    dataErrors: dict = Field(default_factory=dict)


class BenchmarkPoint(BaseModel):
    t: str
    portfolio: float
    btcBuyHold: float
    cashAfterTax: float


class TaxScenarioRow(BaseModel):
    fy: str
    scenario: Literal["A", "B"]
    realizedGainUsd: float
    taxUsd: float
    tdsCreditUsd: float
    gstFeesUsd: float
    afterTaxPnlUsd: float
    disclaimer: str = MANDATORY_TAX_DISCLAIMER


class KillSwitchRequest(BaseModel):
    payload: str
    signature: str


# Global in-memory state for paper simulation & inspection
_governor = DrawdownGovernor()
_tax_ledger = TaxLedger()


# ---------------------------------------------------------------------------------------------
# Every figure below is COMPUTED. Until 2026-12-05 these five endpoints returned hard-coded
# numbers (+18.4% YTD, 58.4% exposure, a $342.50 taxable gain, an invented benchmark curve) and
# the page presented them as live. v2 has no paper ledger: it computes model TARGETS from live
# daily prices but holds nothing, so actual exposure is 0% and P&L is $0 until it trades.
# ---------------------------------------------------------------------------------------------
_V2_BASKET = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"]
_model_cache: dict = {}
_MODEL_TTL_S = 900.0


def _model_state() -> dict:
    """Live trend-sleeve model: per-asset composite signal, EWMA vol and vol-targeted weights."""
    import time
    from app.v2.sleeve_trend import (compute_asset_signals, compute_ewma_volatility,
                                     compute_portfolio_target_weights)
    hit = _model_cache.get("m")
    if hit and time.time() - hit[0] < _MODEL_TTL_S:
        return hit[1]
    data, sig, vol, errors = {}, {}, {}, {}
    for sym in _V2_BASKET:
        try:
            df = get_daily_asset(sym)
            if len(df) < 260:
                raise ValueError(f"only {len(df)} daily bars")
            data[sym] = df
            sig[sym] = float(compute_asset_signals(df)["composite_signal"].iloc[-1])
            vol[sym] = float(compute_ewma_volatility(df).iloc[-1])
        except Exception as exc:  # noqa: BLE001 - reported per asset, never invented
            errors[sym] = repr(exc)[:160]
    weights = {}
    if data:
        out = compute_portfolio_target_weights(data, current_weights=None,
                                               sigma_target=settings_v2.sigma_target)
        weights = {k: float(v) for k, v in (out.get("final_targets") or {}).items()}
    state = {"signal": sig, "vol": vol, "weights": weights, "errors": errors,
             "as_of": datetime.now(timezone.utc).isoformat()}
    _model_cache["m"] = (time.time(), state)
    return state


@router.get("/snapshot", response_model=PortfolioSnapshot)
def get_snapshot() -> PortfolioSnapshot:
    """Portfolio snapshot. v2 holds no positions (model only), so exposure is the truth: 0%."""
    equity = settings_v2.account_equity_usd
    state = _governor.update(equity)
    is_rec, delta_usd, _ = reconcile_ledger(equity, equity)
    gov_state = state["governor_state"]
    if gov_state not in ("NORMAL", "HALVED", "CASH"):
        gov_state = "NORMAL"
    m = _model_state()
    return PortfolioSnapshot(
        asOf=m["as_of"],
        equityUsd=round(equity, 2),
        cashPct=100.0,
        grossExposurePct=0.0,
        volTargetPct=round(settings_v2.sigma_target * 100.0, 1),
        realizedVolPct=0.0,
        drawdownPct=round(abs(state["drawdown_pct"]) * 100.0, 2),
        governor=gov_state,
        ledgerReconciled=is_rec,
        deltaUsd=round(delta_usd, 4),
        mode="model_only",
        modelGrossPct=round(sum(m["weights"].values()) * 100.0, 1),
        dataErrors=m["errors"],
    )


@router.get("/targets", response_model=List[TargetPosition])
def get_targets() -> List[TargetPosition]:
    """Live model target weights. currentWeight is 0 because v2 holds nothing."""
    m = _model_state()
    rows = []
    for sym in _V2_BASKET:
        if sym not in m["signal"]:
            continue
        w = round(m["weights"].get(sym, 0.0), 4)
        rows.append(TargetPosition(
            asset=sym,
            signal=round(m["signal"][sym], 4),
            volPct=round(m["vol"][sym] * 100.0, 1),
            targetWeight=w,
            currentWeight=0.0,
            action="BUY" if w > 0 else "HOLD",
            estTaxCostUsd=0.0,  # buying from cash realizes no gain
        ))
    return rows


@router.get("/sleeves", response_model=List[SleeveStatus])
def get_sleeves() -> List[SleeveStatus]:
    """Sleeve T (trend) from the live model; Sleeve C (carry) from live BTC funding."""
    m = _model_state()
    gross = sum(m["weights"].values())
    long_names = [k.replace("USDT", "") for k, v in m["weights"].items() if v > 0]
    trend_reason = (
        f"Model would hold {', '.join(long_names)} ({gross * 100:.1f}% gross). Stage A: not traded."
        if gross > 0 else "All composite trend signals flat or negative: model holds cash. Stage A: not traded."
    )
    carry_alloc, carry_econ, carry_reason = 0.0, False, "Funding feed unavailable"
    try:
        from app.data.binance import fetch_funding_history
        hist = fetch_funding_history("BTCUSDT", limit=90)
        fr = float(sum(hist) / len(hist)) if hist else 0.0
        c = evaluate_carry_sleeve("BTCUSDT", rolling_funding_rate_8h=fr)
        carry_econ = bool(c.economic)
        carry_alloc = float(c.target_allocation_pct) if carry_econ else 0.0
        carry_reason = (f"Net APR {c.net_annual_apr * 100:.2f}% from live BTC funding (30d avg "
                        f"{fr * 100:.4f}%/8h). " + (c.rejection_reason or "Economic.") + " Stage A: not traded.")
    except Exception as exc:  # noqa: BLE001
        carry_reason = f"Funding feed unavailable: {exc!r}"[:200]
    return [
        SleeveStatus(sleeve="trend", stage=Stage.STAGE_A, allocationPct=round(gross * 100.0, 1),
                     economic=gross > 0, reason=trend_reason, netPctYtd=0.0, drawdownPct=0.0),
        SleeveStatus(sleeve="carry", stage=Stage.STAGE_A, allocationPct=round(carry_alloc, 1),
                     economic=carry_econ, reason=carry_reason, netPctYtd=0.0, drawdownPct=0.0),
    ]


@router.get("/tax", response_model=List[TaxScenarioRow])
def get_tax() -> List[TaxScenarioRow]:
    """Tax figures from the v2 tax ledger. No disposals yet, so every figure is zero."""
    rows: List[TaxScenarioRow] = []
    for fs in _tax_ledger.get_financial_year_summaries():
        rows.append(TaxScenarioRow(fy=fs.financial_year, scenario="A", realizedGainUsd=round(fs.net_realized_pnl_usd, 2),
                                   taxUsd=round(fs.scenario_a_tax_usd, 2), tdsCreditUsd=round(fs.tds_credits_usd, 2),
                                   gstFeesUsd=round(fs.total_gst_fees_usd, 2), afterTaxPnlUsd=round(fs.after_tax_pnl_scenario_a_usd, 2)))
        rows.append(TaxScenarioRow(fy=fs.financial_year, scenario="B", realizedGainUsd=round(fs.net_realized_pnl_usd, 2),
                                   taxUsd=round(fs.scenario_b_tax_usd, 2), tdsCreditUsd=round(fs.tds_credits_usd, 2),
                                   gstFeesUsd=round(fs.total_gst_fees_usd, 2), afterTaxPnlUsd=round(fs.after_tax_pnl_scenario_b_usd, 2)))
    if not rows:
        fy = get_financial_year(datetime.now(timezone.utc))
        rows = [TaxScenarioRow(fy=fy, scenario=sc, realizedGainUsd=0.0, taxUsd=0.0, tdsCreditUsd=0.0,
                               gstFeesUsd=0.0, afterTaxPnlUsd=0.0) for sc in ("A", "B")]
    return rows


@router.get("/tax/ca-export")
def get_tax_ca_export():
    """Generates and downloads a CSV export formatted for Chartered Accountant review."""
    csv_data = _tax_ledger.export_ca_csv()
    return Response(
        content=csv_data,
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=v2_tax_disposals_ca_schedule.csv"},
    )


@router.get("/benchmarks", response_model=List[BenchmarkPoint])
def get_benchmarks() -> List[BenchmarkPoint]:
    """BACKTEST (not live P&L): Sleeve T on BTC vs BTC buy-and-hold vs after-tax cash, last 365 days,
    computed from real daily prices and normalised to 1.0 at the window start."""
    try:
        df = get_daily_asset("BTCUSDT")
        res = evaluate_sleeve_trend(df, "BTCUSDT", sigma_target=settings_v2.sigma_target)
    except Exception:  # noqa: BLE001
        return []
    eq, bh = res.equity_curve, res.bh_equity_curve
    if eq is None or len(eq) < 30:
        return []
    eq, bh = eq.iloc[-365:], bh.iloc[-365:]
    eq0, bh0 = float(eq.iloc[0]), float(bh.iloc[0])
    cash_rate = 0.065 * (1.0 - 0.312)   # 6.5% deposit rate taxed at the 31.2% slab
    idx = list(range(0, len(eq), 14)) + ([len(eq) - 1] if (len(eq) - 1) % 14 else [])
    t0 = eq.index[0]
    out = []
    for i in idx:
        t = eq.index[i]
        days = (t - t0).days if hasattr(t - t0, "days") else i
        out.append(BenchmarkPoint(
            t=t.strftime("%Y-%m-%d") if hasattr(t, "strftime") else str(t),
            portfolio=round(float(eq.iloc[i]) / eq0, 4) if eq0 else 1.0,
            btcBuyHold=round(float(bh.iloc[i]) / bh0, 4) if bh0 else 1.0,
            cashAfterTax=round((1.0 + cash_rate) ** (days / 365.0), 4),
        ))
    return out


@router.get("/promotion")
def get_promotion():
    """Returns evidence gate checklist and promotion readiness status across stages A, B, C, D."""
    btc_df = get_daily_asset("BTCUSDT")
    eth_df = get_daily_asset("ETHUSDT")
    spec_hash = "3704e9e742e5ee9bcaa491df0c919fba0af23e65417ce106369e09a3803f6497"

    status_t = evaluate_sleeve_t_stage_a_to_b(btc_df, eth_df, {}, spec_hash)
    status_c = evaluate_sleeve_c_stage_a_to_b(spec_hash)

    return {
        "sleeve_t": {
            "current_stage": status_t.current_stage.value,
            "target_stage": status_t.target_stage.value,
            "eligible": status_t.eligible_for_promotion,
            "summary_verdict": status_t.summary_verdict,
            "gates": [
                {
                    "name": g.gate_name,
                    "target": g.target_description,
                    "observed": str(g.observed_value),
                    "threshold": str(g.threshold),
                    "passed": g.passed,
                    "details": g.details,
                }
                for g in status_t.gates
            ],
        },
        "sleeve_c": {
            "current_stage": status_c.current_stage.value,
            "target_stage": status_c.target_stage.value,
            "eligible": status_c.eligible_for_promotion,
            "summary_verdict": status_c.summary_verdict,
            "gates": [
                {
                    "name": g.gate_name,
                    "target": g.target_description,
                    "observed": str(g.observed_value),
                    "threshold": str(g.threshold),
                    "passed": g.passed,
                    "details": g.details,
                }
                for g in status_c.gates
            ],
        },
        "disclaimer": MANDATORY_TAX_DISCLAIMER,
    }


@router.post("/kill")
def emergency_kill_switch(req: KillSwitchRequest) -> dict:
    """Stage D: HMAC-protected emergency shutdown endpoint."""
    is_valid = verify_hmac_kill_switch(req.payload.encode("utf-8"), req.signature)
    if not is_valid:
        raise HTTPException(status_code=403, detail="Invalid HMAC-SHA256 signature.")

    # Trigger emergency drawdown governor to 100% cash
    _governor.trip_20pct_halt()
    return {
        "status": "HALTED",
        "action": "EMERGENCY_SHUTDOWN",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "detail": "Portfolio engine transitioned to 100% Cash. All orders cancelled. Live locked.",
    }
