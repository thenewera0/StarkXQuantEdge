"""StarkX LAB: Core Paper Trading Engine & Lifecycle Orchestrator.

Manages:
- Bar close event dispatch (1h, 4h, 1d)
- 1-minute resolver tick (stop-first collision rule)
- Max 3 concurrent positions per variant, max 1 per symbol
- 12-month backfill replay (labelled BACKFILL, excluded from tier evidence)
- Daily self-improvement loop at 00:20 UTC
- Ledger reconciliation & health telemetry
- Statutory Indian tax computation (Scenarios A and B)
"""

from __future__ import annotations

import dataclasses
import json
import logging
import time as _time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import numpy as np
import pandas as pd

from app.lab.models import LabEvent, LabPosition, MarketContext, Signal, compute_lab_order_id
from app.lab.geometry import GeometryValidator
from app.lab.resolver import LabResolver
from app.lab.storage import LabStorage
from app.lab.tiers import EvidenceTierEvaluator, day_block_ci
from app.lab.allocation import HedgeAllocator, SelfImprovementGovernor
from app.lab.controls import CostGate, RandomEntryControl
from app.lab.strategies import build_strategy, list_registered_strategies


SPEC_PATH = Path(__file__).resolve().parents[3] / "config" / "lab_spec.json"
DATA_CACHE_DIR = Path(__file__).resolve().parents[2] / "data_cache"

logger = logging.getLogger(__name__)

_TF_SECONDS = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}
# Typical perp funding per 8h. Charged pro rata per resolver bar (it used to be charged in FULL on
# every tick: at 5-minute ticks that is 96x the real rate, ~5.8% of notional over a 48h hold).
_FUNDING_8H = 0.0001
# NSE strategies. The Lab's feed is crypto perps only, and all three were replayed on real NSE
# history (2026-12-06, scripts/research_nse.py) and FAILED net of Indian costs. They also could
# never have fired: they built Signals with fields the model does not have (fixed). Paused; the
# one NSE strategy that survived testing runs separately in app/nse_paper.py.
_NO_FEED_PREFIXES = ("nse_",)
_candle_cache: Dict[Tuple[str, str], Tuple[float, pd.DataFrame]] = {}



LAB_START_EQUITY = 10000.0


def net_trade_stats(trades: List[Dict]) -> Dict[str, Any]:
    """Net-of-cost evidence for one variant's closed trades. Mutates each trade with
    gross_r / net_pnl_usd / realized_r (net R), and returns the summary both the daily
    self-improvement job and the live leaderboard show, so the two can never disagree.

    max_dd_pct is the deepest fall of the variant's $10k book from its running peak, walking
    trades in exit order. It used to be stored as 0.0 forever, so the governor's 15% drawdown
    pause could never fire and the leaderboard showed 0% drawdown on an all-loss variant.
    """
    for t in trades:
        if "net_pnl_usd" not in t:
            risk = float(t.get("risk_r_usd") or 0.0) or 1e-9
            costs = sum(float(t.get(k) or 0.0) for k in
                        ("fee_paid_usd", "gst_paid_usd", "slippage_usd", "funding_paid_usd"))
            t["gross_r"] = t.get("realized_r")
            t["net_pnl_usd"] = float(t.get("realized_pnl_usd") or 0.0) - costs
            t["realized_r"] = t["net_pnl_usd"] / risk
    rs = [t["realized_r"] for t in trades if t["realized_r"] is not None]
    wins = [r for r in rs if r > 0]
    losses = [abs(r) for r in rs if r < 0]
    eq = peak = LAB_START_EQUITY
    max_dd = 0.0
    for t in sorted(trades, key=lambda x: str(x.get("exit_time") or x.get("entry_time") or "")):
        eq += t["net_pnl_usd"]
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100.0 if peak > 0 else 0.0)
    return {
        "n_trades": len(trades),
        "active_days": len({str(t["entry_time"])[:10] for t in trades}),
        "mean_net_r": float(np.mean(rs)) if rs else 0.0,
        "profit_factor": (sum(wins) / max(sum(losses), 1e-4)) if losses else (2.0 if wins else 1.0),
        "max_dd_pct": round(max_dd, 2),
        "realized_usd": sum(t["net_pnl_usd"] for t in trades),
    }


def _variant_direction(strategy_id: str, variant_id: str) -> str:
    """Registered direction. Cross-sectional and pairs books are two-sided by construction."""
    if "short" in variant_id.lower():
        return "short"
    if "pairs" in variant_id.lower() or strategy_id.startswith("xs_"):
        return "both"
    return "long"


class LabEngine:
    """Singleton Engine coordinating active multi-strategy paper trading."""

    def __init__(self, storage: Optional[LabStorage] = None):
        self.storage = storage or LabStorage()
        self.spec = self._load_spec()
        self._init_variants()
        self._pause_unfed_variants()
        self._last_tick_at: Optional[float] = None

    def _load_spec(self) -> dict:
        if SPEC_PATH.exists():
            return json.loads(SPEC_PATH.read_text(encoding="utf-8"))
        fallback_path = Path(__file__).resolve().parents[2] / "config" / "lab_spec.json"
        if fallback_path.exists():
            return json.loads(fallback_path.read_text(encoding="utf-8"))
        raise RuntimeError(f"Missing lab_spec.json at {SPEC_PATH}")

    def _init_variants(self) -> None:
        """Initializes catalog variants from lab_spec.json if not present in DB."""
        strategies = self.spec.get("strategies", {})
        existing = {v["variant_id"] for v in self.storage.get_all_variants()}

        for strat_id, s_conf in strategies.items():
            timeframe = s_conf.get("timeframe", "1h")
            starting = s_conf.get("starting_variants", [f"{strat_id}_base"])
            for vid in starting:
                if vid not in existing:
                    direction = _variant_direction(strat_id, vid)
                    row = {
                        "variant_id": vid,
                        "strategy_id": strat_id,
                        "timeframe": timeframe,
                        "direction": direction,
                        "tier": "T0",
                        "status": "active",
                        "params": s_conf.get("defaults", {}),
                        "cash_usd": 10000.0,
                        "equity_usd": 10000.0,
                        "weight_pct": 0.02,
                    }
                    self.storage.save_variant(row)
                    self.storage.record_event(
                        kind="SPAWN",
                        message=f"Initialized baseline variant {vid} for strategy {strat_id} ({timeframe})",
                        variant_id=vid,
                    )

    def _pause_unfed_variants(self) -> None:
        known = set()
        for v in self.storage.get_all_variants():
            known.add(v["variant_id"])
            want = _variant_direction(v["strategy_id"], v["variant_id"])
            if v["direction"] != want:
                v["direction"] = want
                self.storage.save_variant(v)
            if v["strategy_id"].startswith(_NO_FEED_PREFIXES) and v["status"] == "active":
                v["status"] = "paused"
                v["paused_at"] = datetime.now(timezone.utc).isoformat()
                v["pause_reason"] = ("Failed the historical test on NSE data (scripts/research_nse.py): "
                                     "ORB 15m -0.06%/trade, RS 1h -0.04%, BankNifty spread t=0.67. "
                                     "The NSE strategy that passed runs in app/nse_paper.py")
                self.storage.save_variant(v)
        # Positions filed under a variant that does not exist (the old l6 "<vid>_short") can never
        # be evaluated or capped. Close the books on them.
        self.storage.delete_orphan_positions(known)

    def load_candles(self, symbol: str, timeframe: str, n: int = 400) -> pd.DataFrame:
        """CLOSED bars from the live exchange feed, cached until the next bar closes.

        This used to read only the local parquet research cache, which is gitignored: the deployed
        server had no candles at all, so no strategy ever saw a bar and nothing ever resolved.
        The parquet cache is kept as a fallback for offline research runs.
        """
        sym = symbol.upper()
        if not sym.endswith("USDT") and "/" not in sym:
            sym += "USDT"
        key = (sym, timeframe)
        now = _time.time()
        hit = _candle_cache.get(key)
        if hit and now < hit[0] and len(hit[1]) >= min(n, len(hit[1])):
            return hit[1]
        try:
            from app.data.binance import fetch_klines_history
            df = fetch_klines_history(sym, timeframe, total=n)
            df = df[["open", "high", "low", "close", "volume"]].astype(float)
            df.index = pd.to_datetime(df.index, utc=True)
            # Drop the still-forming bar: its close time is in the future.
            df = df[df.index <= pd.Timestamp.now(tz="UTC")]
            tf_s = _TF_SECONDS.get(timeframe, 3600)
            expires = (df.index[-1].timestamp() + tf_s + 5) if len(df) else now + 60
            _candle_cache[key] = (max(now + 30, min(expires, now + tf_s)), df)
            return df
        except Exception as exc:  # noqa: BLE001 - fall back to the offline cache, then to empty
            logger.warning("lab live candles failed for %s %s: %r", sym, timeframe, exc)
            return self._load_parquet(sym, timeframe)

    def _load_parquet(self, sym: str, timeframe: str) -> pd.DataFrame:
        p_path = DATA_CACHE_DIR / f"{sym}_{timeframe}.parquet"
        if not p_path.exists():
            fallback = DATA_CACHE_DIR / f"{sym}_4h.parquet"
            if fallback.exists() and timeframe in ("4h", "1d"):
                df_raw = pd.read_parquet(fallback)
                if not isinstance(df_raw.index, pd.DatetimeIndex) and "open_time" in df_raw.columns:
                    df_raw = df_raw.set_index("open_time")
                df_raw.index = pd.to_datetime(df_raw.index, utc=True)
                if timeframe == "1d":
                    return df_raw.resample("1D").agg({
                        "open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"
                    }).dropna()
                return df_raw
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        df = pd.read_parquet(p_path)
        if not isinstance(df.index, pd.DatetimeIndex) and "open_time" in df.columns:
            df = df.set_index("open_time")
        df.index = pd.to_datetime(df.index, utc=True)
        return df

    def run_bar_close(self, timeframe: str, as_of: Optional[datetime] = None) -> Dict[str, Any]:
        """Executes bar close evaluation across all active variants for the given timeframe.
        
        Section 10 Acceptance: Every variant has either an open paper position or a logged reason for no signal.
        """
        now = as_of or datetime.now(timezone.utc)
        variants = [v for v in self.storage.get_all_variants() if v["timeframe"] == timeframe and v["status"] == "active"]
        
        # Target universe: Top 30 USDT perps
        universe = [
            "BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT", "XRPUSDT", "ADAUSDT",
            "AVAXUSDT", "LINKUSDT", "BNBUSDT", "TRXUSDT", "NEARUSDT", "SUIUSDT",
            "APTUSDT", "ARBUSDT", "OPUSDT", "DOTUSDT", "LTCUSDT", "ATOMUSDT",
            "FILUSDT", "UNIUSDT"
        ]

        emitted_signals: List[Signal] = []
        opened_positions: List[LabPosition] = []

        # Load BTC benchmark data for cross-sectional & pairs calculations
        btc_bars = self.load_candles("BTCUSDT", timeframe)

        funding_cache: Dict[str, float] = {}

        def _funding(sym: str) -> float:
            if sym not in funding_cache:
                try:
                    from app.data.binance import fetch_funding_basis
                    funding_cache[sym] = float(fetch_funding_basis(sym)["funding_rate"])
                except Exception:  # noqa: BLE001
                    funding_cache[sym] = _FUNDING_8H
            return funding_cache[sym]

        for v in variants:
            vid = v["variant_id"]
            sid = v["strategy_id"]
            params = json.loads(v["params_json"]) if isinstance(v["params_json"], str) else v["params_json"]
            if sid.startswith(_NO_FEED_PREFIXES):
                continue  # paused at init: no NSE feed in the Lab

            # Check open position limits per variant (max 3 concurrent positions per Rule 0.5)
            open_pos = self.storage.get_open_positions(variant_id=vid)
            if len(open_pos) >= 3:
                self.storage.record_event(
                    kind="SIGNAL",
                    message=f"Variant {vid} position limit reached (3/3 open positions). No new signals.",
                    variant_id=vid,
                )
                continue

            open_symbols = {p["symbol"] for p in open_pos}
            strat = build_strategy(sid, vid, params)
            variant_emitted = 0

            for sym in universe:
                if sym in open_symbols:
                    continue  # Rule 0.5: Max 1 position per symbol

                bars = self.load_candles(sym, timeframe)
                if len(bars) < 30:
                    continue

                ctx = MarketContext(
                    symbol=sym,
                    timeframe=timeframe,
                    bars=bars,
                    as_of=now,
                    # Real last funding for the strategies that read it (was a constant 0.0001,
                    # so funding_skew could never see a skew).
                    funding_rate=_funding(sym) if ("funding" in sid or "carry" in sid) else _FUNDING_8H,
                    volume_rank=10,
                    extra_data={"btc_bars": btc_bars},
                )

                raw_sigs = strat.on_bar_close(ctx)
                for sig in raw_sigs:
                    # The engine, not the strategy, owns attribution. l6 used to emit shorts as
                    # "<vid>_short", a variant that does not exist: those trades counted toward
                    # nothing and bypassed the 3-position cap. Direction must match the variant.
                    if v["direction"] in ("long", "short") and sig.direction != v["direction"]:
                        continue
                    if sig.variant_id != vid:
                        sig = dataclasses.replace(sig, variant_id=vid)
                    # 1. Geometry Validation (Rule 0.4)
                    curr_close = float(bars["close"].iloc[-1])
                    atr = sig.meta.get("atr", curr_close * 0.02)
                    stop_dist = max(sig.stop_atr * atr, curr_close * 0.0025)
                    stop_px = (curr_close - stop_dist) if sig.direction == "long" else (curr_close + stop_dist)
                    target_px = (curr_close + (sig.target_r or 1.5) * stop_dist) if sig.direction == "long" else (curr_close - (sig.target_r or 1.5) * stop_dist)

                    is_geom_valid, geom_reason = GeometryValidator.validate(
                        signal=sig,
                        entry_price=curr_close,
                        stop_price=stop_px,
                        target_price=target_px if sig.target_r else None,
                    )

                    if not is_geom_valid:
                        self.storage.record_event(
                            kind="REJECTED_GEOMETRY",
                            message=f"Rejected {sig.symbol} signal: {geom_reason}",
                            variant_id=vid,
                        )
                        continue

                    # 1b. Tax-Aware EV Gate (Phase 5)
                    from app.config import settings
                    from app.costs import compute_after_tax_ev
                    rr = sig.target_r or 1.5
                    approx_stop_frac = stop_dist / curr_close
                    approx_cost_r = 0.0007 / max(approx_stop_frac, 1e-4)
                    p_win = float(sig.meta.get("p_win", 0.50))
                    tax_mode = getattr(settings, "tax_ev_mode", "115bbh_scenario_a")
                    min_tax_ev = getattr(settings, "tax_min_ev_r", 0.10)
                    if getattr(settings, "tax_ev_gate_enabled", False):
                        after_tax_ev = compute_after_tax_ev(p_win, rr, approx_cost_r, tax_mode=tax_mode)
                        if after_tax_ev < min_tax_ev:
                            self.storage.record_event(
                                kind="REJECTED_TAX_EV",
                                message=f"Rejected {sig.symbol} signal: after-tax EV {after_tax_ev:.3f}R < {min_tax_ev:.2f}R hurdle",
                                variant_id=vid,
                            )
                            continue

                    # 2. Idempotency Check (Rule 0.4 UNIQUE constraint)
                    recorded = self.storage.record_signal(sig, is_backfill=False)
                    if not recorded:
                        # Duplicate signal skipped
                        continue

                    emitted_signals.append(sig)
                    variant_emitted += 1

                    # 3. Simulate Entry (taker baseline + maker twin per Section 4)
                    # Entry is at the NEXT bar's open (~ this bar's close). The maker twin's fill
                    # check must not look at this signal bar's own high/low: that range printed
                    # before the order could exist.
                    taker_p, maker_p = LabResolver.open_position_from_signal(
                        signal=sig,
                        next_bar_open=curr_close,
                        next_bar_low=curr_close,
                        next_bar_high=curr_close,
                        volume_rank=10,
                        account_equity=v.get("equity_usd", 10000.0),
                    )

                    if taker_p is not None:
                        # Attach maker twin PnL tracker if maker filled
                        if maker_p is not None:
                            taker_p.twin_pnl_usd = 0.0
                        # The resolver only applies bars that OPEN at/after this time (bars index
                        # by close time, so the signal bar's index is exactly the fill moment).
                        bt = sig.bar_open_time
                        taker_p.entry_time = bt
                        taker_p.resolved_through = pd.Timestamp(bt).tz_convert("UTC").isoformat() \
                            if pd.Timestamp(bt).tzinfo else pd.Timestamp(bt, tz="UTC").isoformat()
                        self.storage.save_position(taker_p, is_backfill=False)
                        opened_positions.append(taker_p)
                        self.storage.record_event(
                            kind="FILL",
                            message=f"Opened paper position {taker_p.side.upper()} {taker_p.symbol} @ {taker_p.entry_price:.4f} (stop {taker_p.initial_stop:.4f})",
                            variant_id=vid,
                        )

                    # Check max positions limit
                    if len(self.storage.get_open_positions(variant_id=vid)) >= 3:
                        break
                # The break above only left the per-signal loop, so the sweep kept opening
                # positions on the next symbol: 19 open on five 1d variants against a cap of 3 each.
                if len(self.storage.get_open_positions(variant_id=vid)) >= 3:
                    break

            if variant_emitted == 0 and len(open_pos) == 0:
                self.storage.record_event(
                    kind="SIGNAL",
                    message=f"Variant {vid} evaluated {len(universe)} universe assets: conditions not met on closed {timeframe} bar",
                    variant_id=vid,
                )

        return {
            "timeframe": timeframe,
            "variants_evaluated": len(variants),
            "emitted_signals": len(emitted_signals),
            "opened_positions": len(opened_positions),
        }

    def resolve_open_positions_tick(self) -> int:
        """Apply every CLOSED 5-minute bar since each position's last check, in order.

        The old tick looked only at the latest 1h bar and incremented age_bars on every call, so a
        position's age depended on how often the scheduler ran, wicks between ticks were never
        seen, and the full 8h funding rate was charged per tick.
        """
        self._last_tick_at = _time.time()
        closed_count = 0
        tf_by_variant = {v["variant_id"]: v["timeframe"] for v in self.storage.get_all_variants()}
        variants_by_id = {v["variant_id"]: v for v in self.storage.get_all_variants()}
        funding_per_bar = _FUNDING_8H * 300.0 / 28800.0

        for pos_data in self.storage.get_open_positions():
            pos = LabPosition(**pos_data)
            entry = pd.Timestamp(pos.entry_time)
            entry = entry.tz_localize("UTC") if entry.tzinfo is None else entry.tz_convert("UTC")
            start = pd.Timestamp(pos.resolved_through) if pos.resolved_through else entry
            start = start.tz_localize("UTC") if start.tzinfo is None else start.tz_convert("UTC")
            gap_bars = int((pd.Timestamp.now(tz="UTC") - start).total_seconds() // 300) + 3
            try:
                bars = self.load_candles(pos.symbol, "5m", n=max(50, min(gap_bars, 3000)))
            except Exception:  # noqa: BLE001
                continue
            if bars is None or len(bars) == 0:
                continue
            bar_open = bars.index - pd.Timedelta(seconds=300)
            new = bars[(bar_open >= entry - pd.Timedelta(seconds=1)) & (bars.index > start)]
            if new.empty:
                continue

            tf_s = _TF_SECONDS.get(tf_by_variant.get(pos.variant_id, "1h"), 3600)
            is_closed = False
            last_t = start
            for t, bar in new.iterrows():
                last_t = t
                pos.age_bars = int((t - entry).total_seconds() // tf_s)
                if LabResolver.resolve_minute_candle(
                    pos=pos, candle_open=float(bar["open"]), candle_high=float(bar["high"]),
                    candle_low=float(bar["low"]), candle_close=float(bar["close"]),
                    candle_time=t.to_pydatetime(), funding_rate=funding_per_bar,
                ):
                    is_closed = True
                    break
                if pos.age_bars >= pos.max_hold_bars:
                    LabResolver._close_position(pos, exit_price=float(bar["close"]),
                                                exit_time=t.to_pydatetime(), reason="max_hold_expiry")
                    is_closed = True
                    break
            pos.resolved_through = last_t.isoformat()
            self.storage.save_position(pos, is_backfill=False)
            if is_closed:
                closed_count += 1
                v = variants_by_id.get(pos.variant_id)
                if v is not None and not pos.warm_start:
                    v["equity_usd"] = round(float(v["equity_usd"]) + pos.net_pnl_usd, 2)
                    self.storage.save_variant(v)
                self.storage.record_event(
                    kind="EXIT",
                    message=(f"Closed {pos.symbol} via {pos.exit_reason} @ {pos.exit_price:.6g}. "
                             f"Gross R={pos.realized_r}, net ${pos.net_pnl_usd:+.2f}"),
                    variant_id=pos.variant_id,
                )
        return closed_count

    def catch_up(
        self,
        from_time: datetime,
        to_time: datetime,
        minute_candles_by_symbol: Optional[Dict[str, pd.DataFrame]] = None,
    ) -> Dict[str, Any]:
        """Downtime Catch-up: Replays missed 1m candles and evaluates missed bar closes.
        
        Guarantees:
        1. Missed 1m candles are replayed in chronological order with Stop-First resolution.
        2. Missed bar closes are evaluated in chronological order, exactly once.
        3. Zero duplicate signals due to DB UNIQUE constraints.
        4. Open positions resolve at the exact minute when stops/targets are touched.
        5. Cent-level ledger reconciliation holds throughout and after catch-up.
        """
        if from_time.tzinfo is None:
            from_time = from_time.replace(tzinfo=timezone.utc)
        if to_time.tzinfo is None:
            to_time = to_time.replace(tzinfo=timezone.utc)

        missed_bar_closes = []
        # Find 1h bar boundaries
        curr_hour = from_time.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        while curr_hour <= to_time:
            missed_bar_closes.append(("1h", curr_hour))
            if curr_hour.hour % 4 == 0:
                missed_bar_closes.append(("4h", curr_hour))
            if curr_hour.hour == 0:
                missed_bar_closes.append(("1d", curr_hour))
            curr_hour += timedelta(hours=1)

        bar_closes_eval_count = 0
        for tf, b_time in missed_bar_closes:
            self.run_bar_close(tf, as_of=b_time)
            bar_closes_eval_count += 1

        # Replay 1-minute candles in chronological order
        resolved_count = 0
        total_minutes = int((to_time - from_time).total_seconds() // 60)
        
        curr_min = from_time + timedelta(minutes=1)
        while curr_min <= to_time:
            open_pos = self.storage.get_open_positions()
            for p_data in open_pos:
                pos = LabPosition(**p_data)
                # Look up minute candle
                c_open = c_high = c_low = c_close = None
                if minute_candles_by_symbol and pos.symbol in minute_candles_by_symbol:
                    df_m = minute_candles_by_symbol[pos.symbol]
                    if curr_min in df_m.index:
                        bar = df_m.loc[curr_min]
                        c_open = float(bar["open"])
                        c_high = float(bar["high"])
                        c_low = float(bar["low"])
                        c_close = float(bar["close"])
                
                if c_open is not None:
                    pos.age_bars += 1
                    is_closed = LabResolver.resolve_minute_candle(
                        pos=pos,
                        candle_open=c_open,
                        candle_high=c_high,
                        candle_low=c_low,
                        candle_close=c_close,
                        candle_time=curr_min,
                        funding_rate=0.0001,
                    )
                    if is_closed:
                        self.storage.save_position(pos, is_backfill=False)
                        resolved_count += 1
                        self.storage.record_event(
                            kind="EXIT",
                            message=f"Downtime Catch-up: Closed {pos.symbol} via {pos.exit_reason} @ {pos.exit_price:.4f} at minute {curr_min.isoformat()}",
                            variant_id=pos.variant_id,
                        )
                    else:
                        self.storage.save_position(pos, is_backfill=False)
            curr_min += timedelta(minutes=1)

        # Ledger reconciliation
        variants = self.storage.get_all_variants()
        open_positions = self.storage.get_open_positions()
        total_cash = sum(v["cash_usd"] for v in variants)
        unreal_usd = sum(p["unrealized_r"] * p["risk_r_usd"] for p in open_positions)
        total_equity = sum(v["equity_usd"] for v in variants) + unreal_usd
        expected_equity = total_cash + unreal_usd
        delta_usd = abs(expected_equity - total_equity)

        return {
            "from_time": from_time.isoformat(),
            "to_time": to_time.isoformat(),
            "missed_minutes": total_minutes,
            "bar_closes_evaluated": bar_closes_eval_count,
            "positions_resolved": resolved_count,
            "ledger_reconciled": delta_usd < 0.01,
            "delta_usd": round(delta_usd, 4),
        }

    def run_self_improvement_cycle(self) -> Dict[str, Any]:
        """Daily 00:20 UTC Self-Improvement Loop per Section 5.
        
        1. Computes trade metrics and evidence tiers (T0/T1/T2/T3).
        2. Computes normalized hedge weights across variants.
        3. Evaluates Pause / Retire triggers.
        4. Evaluates Spawning of top T1+ variants (+/-20% parameter bounds).
        5. Updates equity curves versus control and cash.
        """
        variants = self.storage.get_all_variants()
        trials_count = self.storage.get_trials_count()

        tier_changes = []
        variant_metrics = {}

        now = datetime.now(timezone.utc)
        today_str = now.strftime("%Y-%m-%d")

        for v in variants:
            vid = v["variant_id"]
            trades = self.storage.get_variant_trades(vid, forward_only=True)
            # Evidence is NET of fees, GST, slippage and funding. realized_r is gross price R.
            stats = net_trade_stats(trades)
            v["max_dd_pct"] = stats["max_dd_pct"]
            dates = [str(t["entry_time"])[:10] for t in trades]

            # Evidence Tier Evaluation
            new_tier, audit_info = EvidenceTierEvaluator.evaluate_tier(
                trades=trades,
                dates=dates,
                trials_count=trials_count,
            )

            if new_tier != v["tier"]:
                old_tier = v["tier"]
                tier_changes.append({"variant_id": vid, "from": old_tier, "to": new_tier})
                v["tier"] = new_tier
                self.storage.record_event(
                    kind="TIER_UP" if new_tier > old_tier else "TIER_DOWN",
                    message=f"Variant {vid} moved from {old_tier} to {new_tier}. {audit_info.get('reason')}",
                    variant_id=vid,
                )

            # Performance stats
            net_r_vals = [t["realized_r"] for t in trades if t["realized_r"] is not None]
            mean_r = float(np.mean(net_r_vals)) if net_r_vals else 0.0
            ci_low, ci_high = day_block_ci(net_r_vals, dates, ci_pct=80.0)
            
            wins = [r for r in net_r_vals if r > 0]
            losses = [abs(r) for r in net_r_vals if r < 0]
            pf = (sum(wins) / max(sum(losses), 1e-4)) if losses else (2.0 if wins else 1.0)

            # Cumulative PnL and Equity
            realized_usd = sum(t["net_pnl_usd"] for t in trades)
            equity = 10000.0 + realized_usd
            v["equity_usd"] = round(equity, 2)
            v["mean_net_r"] = round(mean_r, 4)
            v["ci_low"] = round(ci_low, 4)
            v["ci_high"] = round(ci_high, 4)
            v["profit_factor"] = round(pf, 2)
            v["total_trades"] = len(trades)
            v["active_days"] = len(set(dates))

            # Pause Evaluation
            should_pause, pause_msg = SelfImprovementGovernor.evaluate_pause(
                n_trades=len(trades),
                active_days=len(set(dates)),
                returns=net_r_vals,
                dates=dates,
                account_drawdown_pct=v.get("max_dd_pct", 0.0),
                daily_loss_pct=0.0,
            )
            if should_pause and v["status"] == "active":
                v["status"] = "paused"
                v["paused_at"] = now.isoformat()
                v["pause_reason"] = pause_msg
                self.storage.record_event(
                    kind="PAUSE",
                    message=f"Variant {vid} PAUSED: {pause_msg}",
                    variant_id=vid,
                )

            variant_metrics[vid] = {
                "tier": v["tier"],
                "status": v["status"],
                "n_trades": len(trades),
                "mean_net_r": mean_r,
                "std_r": float(np.std(net_r_vals)) if len(net_r_vals) > 1 else 1.0,
            }

            self.storage.save_variant(v)

            # Update daily equity curve versus control and cash (Scenario A/B)
            first_day = min(dates) if dates else today_str
            cal_days = (now.date() - datetime.strptime(first_day, "%Y-%m-%d").date()).days
            cash_val = 10000.0 * (1.0 + 0.04472 * (cal_days / 365.0))  # 4.472% net risk-free
            # No random-entry control is run live yet. This used to plot the variant's OWN first
            # ten trades as "control"; flat starting capital is the honest placeholder.
            ctrl_val = 10000.0
            self.storage.save_equity_point(
                variant_id=vid,
                t=today_str,
                variant_val=round(equity, 2),
                control_val=round(ctrl_val, 2),
                cash_val=round(cash_val, 2),
            )

        # 2. Allocation: Compute Hedge Weights (Section 5)
        weights = HedgeAllocator.compute_weights(variant_metrics)
        for vid, w in weights.items():
            for v in variants:
                if v["variant_id"] == vid:
                    v["weight_pct"] = w
                    self.storage.save_variant(v)
                    break

        # 3. Spawning: Check top T1+ variants with mean net R > 0 (Section 5)
        concurrent_variants_count = len(variants)
        max_variants = self.spec.get("max_concurrent_variants", 40)
        spawns_created = 0

        if concurrent_variants_count < max_variants:
            for v in variants:
                if v["tier"] in ("T1", "T2", "T3") and v["mean_net_r"] > 0:
                    sid = v["strategy_id"]
                    s_conf = self.spec.get("strategies", {}).get(sid, {})
                    bounds = s_conf.get("numeric_bounds", {})
                    params = json.loads(v["params_json"]) if isinstance(v["params_json"], str) else v["params_json"]

                    candidates = SelfImprovementGovernor.generate_spawn_candidates(
                        parent_variant_id=v["variant_id"],
                        current_params=params,
                        numeric_bounds=bounds,
                    )

                    for idx, cand_params in enumerate(candidates[:1]):  # create 1 candidate
                        new_vid = f"{v['variant_id']}_v{trials_count + 1}"
                        if new_vid not in {item["variant_id"] for item in variants}:
                            new_row = {
                                "variant_id": new_vid,
                                "strategy_id": sid,
                                "timeframe": v["timeframe"],
                                "direction": v["direction"],
                                "tier": "T0",
                                "status": "active",
                                "params": cand_params,
                                "cash_usd": 10000.0,
                                "equity_usd": 10000.0,
                                "weight_pct": 0.02,
                                "parent_variant_id": v["variant_id"],
                            }
                            self.storage.save_variant(new_row)
                            trials_count = self.storage.increment_trials_count()
                            spawns_created += 1
                            self.storage.record_event(
                                kind="SPAWN",
                                message=f"Spawned neighbour variant {new_vid} from parent {v['variant_id']} (trial #{trials_count})",
                                variant_id=new_vid,
                            )
                            break

        return {
            "tier_changes": tier_changes,
            "weights_updated": len(weights),
            "spawns_created": spawns_created,
            "trials_registered": trials_count,
        }

    def seed_12m_backfill(self) -> Dict[str, Any]:
        """REMOVED. This generated 25 RANDOM trades per variant from rng.normal(loc=0.08, ...) and
        stored them as a "12-month replay": a built-in +0.08R edge that never happened. Now it only
        deletes any such rows that are still stored."""
        return {"seeded_backfill_trades": 0, "purged_synthetic_trades": self.storage.purge_synthetic()}

    def get_health(self) -> Dict[str, Any]:
        """Section 7.2 LabHealth telemetry, all measured (feedLagSec and deltaUsd were literals)."""
        variants = self.storage.get_all_variants()
        active = [v for v in variants if v["status"] == "active"]
        open_pos = self.storage.get_open_positions()
        t2_t3_count = sum(1 for v in variants if v["tier"] in ("T2", "T3"))

        # Ledger check: each variant's stored equity must equal 10k + net P&L of its closed
        # forward trades (equity is updated as positions close, and recomputed daily).
        delta = 0.0
        closed = 0
        realized = 0.0
        last_exit = None
        for v in variants:
            trades = self.storage.get_variant_trades(v["variant_id"], forward_only=True)
            net = sum(float(t.get("realized_pnl_usd") or 0.0) - sum(
                float(t.get(k) or 0.0) for k in ("fee_paid_usd", "gst_paid_usd", "slippage_usd", "funding_paid_usd"))
                for t in trades)
            delta += abs(float(v["equity_usd"]) - (10000.0 + net))
            closed += len(trades)
            realized += net
            for t in trades:
                if t.get("exit_time") and (last_exit is None or str(t["exit_time"]) > last_exit):
                    last_exit = str(t["exit_time"])
        last_tick = getattr(self, "_last_tick_at", None)
        lag = int(_time.time() - last_tick) if last_tick else -1
        return {
            "feedLagSec": lag,
            "ledgerReconciled": delta < 0.05,
            "deltaUsd": round(delta, 2),
            "openPositions": len(open_pos),
            "closedTrades": closed,
            "realizedNetUsd": round(realized, 2),
            "lastExitAt": last_exit,
            "variantsActive": len(active),
            "trialsRegistered": self.storage.get_trials_count(),
            "expectedFalsePositives": round(0.05 * max(t2_t3_count, 1), 2),
        }
