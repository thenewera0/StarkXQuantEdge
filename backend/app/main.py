"""FastAPI app — Phase 0 foundations + Phase 1b reasoning.

Endpoints:
  GET  /health                       -> liveness
  GET  /signal/{symbol}              -> deterministic factor score + trade levels
  GET  /signal/{symbol}/explain      -> same, plus an LLM-written (or fallback) rationale
  POST /webhook/tradingview          -> token-verified stub for Pine alerts (Phase 3)
"""

from __future__ import annotations

import hmac
import logging
from contextlib import asynccontextmanager

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import __version__, db, learning, performance, persistence, resolver, scanner
from .config import settings
from .llm import build_rationale, run_debate
from .signal_service import compute_signal, get_candles

logger = logging.getLogger("cockpit.resolver")
_scheduler = BackgroundScheduler(daemon=True)


def _resolver_job() -> None:
    try:
        summary = resolver.resolve_open_signals()
        if summary.get("resolved"):
            logger.info("resolver: %s", summary)
    except Exception:  # noqa: BLE001 - a scheduled job must never crash the loop
        logger.exception("resolver job failed")


def _scanner_job() -> None:
    try:
        summary = scanner.scan_once()
        if summary.get("emitted"):
            logger.info("scanner emitted %s signal(s)", summary["emitted"])
    except Exception:  # noqa: BLE001
        logger.exception("scanner job failed")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Start the auto-outcome resolver only when persistence is on.
    if settings.resolver_enabled and db.enabled():
        _scheduler.add_job(
            _resolver_job, "interval", minutes=settings.resolver_interval_minutes,
            id="resolver", replace_existing=True, max_instances=1,
        )
        # Weekly champion/challenger weight retrain (heavier; weight changes stay deliberate).
        _scheduler.add_job(
            lambda: learning.train_and_gate(), "interval", weeks=1,
            id="retrain", replace_existing=True, max_instances=1,
        )
        # Meta-model re-evaluates on a fast cadence (lightweight) now that shadow-learning feeds it
        # data quickly — so shadow->gating promotion / demotion tracks recent behaviour.
        def _meta_retrain() -> None:
            from . import meta_model
            meta_model.train_and_gate()
        _scheduler.add_job(
            _meta_retrain, "interval", days=settings.meta_retrain_days,
            id="meta_retrain", replace_existing=True, max_instances=1,
        )
        # Autonomous scanner: find + give signals across popular pairs.
        if settings.scanner_enabled:
            _scheduler.add_job(
                _scanner_job, "interval", minutes=settings.scanner_interval_minutes,
                id="scanner", replace_existing=True, max_instances=1,
            )
        # Flash Bot: fast 5m/15m sweep — the high-frequency half of the system.
        if settings.flash_enabled:
            def _flash_job() -> None:
                from . import flash
                try:
                    flash.scan()
                except Exception:
                    logger.exception("flash scan failed")
            _scheduler.add_job(
                _flash_job, "interval", minutes=settings.flash_interval_minutes,
                id="flash", replace_existing=True, max_instances=1,
            )
        # StarkX Lab: multi-strategy PAPER sandbox. Until 2026-12-05 nothing scheduled it, so its
        # 18 variants never evaluated a bar in production.
        if settings.lab_enabled:
            def _lab_bar_close() -> None:
                from datetime import datetime as _dt, timezone as _tz
                from .lab.api import get_engine
                hour = _dt.now(_tz.utc).hour
                tfs = ["1h"] + (["4h"] if hour % 4 == 0 else []) + (["1d"] if hour == 0 else [])
                eng = get_engine()
                for tf in tfs:
                    try:
                        logger.info("lab bar close %s: %s", tf, eng.run_bar_close(tf))
                    except Exception:
                        logger.exception("lab bar close %s failed", tf)

            def _lab_resolve() -> None:
                from .lab.api import get_engine
                try:
                    get_engine().resolve_open_positions_tick()
                except Exception:
                    logger.exception("lab resolver failed")

            def _lab_daily() -> None:
                from .lab.api import get_engine
                try:
                    eng = get_engine()
                    logger.info("lab self-improvement: %s", eng.run_self_improvement_cycle())
                    eng.storage.prune_events()
                except Exception:
                    logger.exception("lab daily cycle failed")

            _scheduler.add_job(_lab_bar_close, "cron", minute=1, id="lab_bar_close",
                               replace_existing=True, max_instances=1, misfire_grace_time=600)
            _scheduler.add_job(_lab_resolve, "interval", minutes=5, id="lab_resolve",
                               replace_existing=True, max_instances=1)
            _scheduler.add_job(_lab_daily, "cron", hour=0, minute=20, id="lab_daily",
                               replace_existing=True, max_instances=1, misfire_grace_time=3600)
        # Allocation books: forward paper ledger for basket / trend hedge / blend. Daily marks
        # after the UTC close, plus one catch-up shortly after boot (Render restarts often).
        if settings.paper_books_enabled:
            def _books_job() -> None:
                from . import allocation_books
                try:
                    logger.info("paper books: %s", allocation_books.run_daily())
                except Exception:
                    logger.exception("paper books job failed")
            from datetime import datetime as _dt2, timedelta as _td2
            _scheduler.add_job(_books_job, "cron", hour=0, minute=40, id="paper_books",
                               replace_existing=True, max_instances=1, misfire_grace_time=6 * 3600)
            _scheduler.add_job(_books_job, "date", run_date=_dt2.now() + _td2(minutes=3),
                               id="paper_books_boot", replace_existing=True)
        # NSE index RSI(2) pullback paper ledger: after the NSE close (15:50 IST = 10:20 UTC),
        # weekdays, plus a catch-up after boot.
        if settings.nse_paper_enabled:
            def _nse_job() -> None:
                from . import nse_paper as _nse
                try:
                    logger.info("nse paper: %s", _nse.run_daily())
                except Exception:
                    logger.exception("nse paper job failed")
            from datetime import datetime as _dt3, timedelta as _td3, timezone as _tz3
            _scheduler.add_job(_nse_job, "cron", day_of_week="mon-fri", hour=10, minute=20,
                               timezone=_tz3.utc, id="nse_paper", replace_existing=True,
                               max_instances=1, misfire_grace_time=6 * 3600)
            _scheduler.add_job(_nse_job, "date", run_date=_dt3.now() + _td3(minutes=4),
                               id="nse_paper_boot", replace_existing=True)
        # Funding-carry arbitrage detector (hourly; funding updates slowly).
        if settings.arb_funding_enabled:
            def _arb_job() -> None:
                from . import arb
                try:
                    arb.scan_funding_carry()
                    if settings.arb_triangular_enabled:
                        arb.triangular_scan()
                    if settings.arb_cross_enabled:
                        arb.cross_exchange_scan()
                except Exception:
                    logger.exception("arb scan failed")
            _scheduler.add_job(
                _arb_job, "interval", hours=1,
                id="arb", replace_existing=True, max_instances=1,
            )
        # Cloud keep-alive: ping health endpoint every 9 minutes to prevent Render free-tier sleep
        if settings.app_env != "test":
            def _keepalive_job() -> None:
                import os
                import urllib.request
                try:
                    render_url = os.getenv("RENDER_EXTERNAL_URL") or "https://starkxquantedge.onrender.com"
                    urllib.request.urlopen(f"{render_url}/health", timeout=10)
                except Exception:
                    pass
            _scheduler.add_job(
                _keepalive_job, "interval", minutes=9,
                id="keepalive", replace_existing=True, max_instances=1,
            )
        learning.refresh()
        _scheduler.start()
        logger.info(
            "scheduler up: resolver %smin, scanner %smin, weekly retrain",
            settings.resolver_interval_minutes, settings.scanner_interval_minutes,
        )
    try:
        yield
    finally:
        if _scheduler.running:
            _scheduler.shutdown(wait=False)


app = FastAPI(title="Universal Signal Cockpit", version=__version__, lifespan=lifespan)

# Allow the Next.js cockpit to call the API. Set CORS_ORIGINS to your Vercel URL in production.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
    allow_methods=["*"],
    allow_headers=["*"],
)

from .v2.api import router as v2_router
app.include_router(v2_router)

from .lab.api import router as lab_router
app.include_router(lab_router)


@app.exception_handler(RuntimeError)
async def _data_error_handler(request: Request, exc: RuntimeError) -> JSONResponse:
    # Data-provider failures (e.g., an upstream API blocking us) return a clean 503 with CORS
    # headers instead of a raw 500 that the browser reports as "Failed to fetch".
    return JSONResponse(status_code=503, content={"detail": f"data provider unavailable: {exc}"})


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "version": __version__, "env": settings.app_env}


# symbol is a query param (not a path param) because forex symbols contain '/'
# (e.g. EUR/USD), which servers decode in the path and mis-route.


@app.get("/signal")
def signal(
    symbol: str = Query(..., min_length=1),
    interval: str = Query("1h"),
    market: str = Query("crypto"),
    limit: int = Query(500, ge=210, le=1000),
    with_flow: bool = Query(True),
) -> dict:
    return compute_signal(symbol, interval, market=market, limit=limit, with_flow=with_flow)


@app.get("/explain")
def signal_explain(
    symbol: str = Query(..., min_length=1),
    interval: str = Query("1h"),
    market: str = Query("crypto"),
    limit: int = Query(500, ge=210, le=1000),
    with_flow: bool = Query(True),
) -> dict:
    sig = compute_signal(symbol, interval, market=market, limit=limit, with_flow=with_flow)
    sig["explanation"] = build_rationale(sig)
    return sig


@app.get("/decision")
def decision(
    symbol: str = Query(..., min_length=1),
    interval: str = Query("4h"),
    market: str = Query("crypto"),
    limit: int = Query(500, ge=210, le=1000),
) -> dict:
    """Full pipeline: deterministic signal -> Bull/Bear/Risk-Manager debate -> final conviction.

    The headline label stays the deterministic one (numbers are the anchor). The debate sets the
    final conviction and flags whether the AI agrees with the model.
    """
    sig = compute_signal(symbol, interval, market=market, limit=limit)
    sig["explanation"] = build_rationale(sig)
    debate = run_debate(sig)

    # Blend: deterministic confidence and the risk manager's conviction, nudged down on disagreement.
    penalty = {"agree": 1.0, "caution": 0.85, "disagree": 0.6}.get(debate["agreement"], 0.85)
    final_conf = round(min(100.0, (0.5 * sig["confidence"] + 0.5 * debate["conviction"]) * penalty), 1)
    sig["debate"] = debate
    sig["final"] = {
        "label": sig["label"],
        "agreement": debate["agreement"],
        "conviction": debate["conviction"],
        "final_confidence": final_conf,
    }
    # Best-effort persistence: returns an id when the DB is configured, else None.
    sig["signal_id"] = persistence.log_decision(sig)
    return sig


@app.get("/candles")
def candles(
    symbol: str = Query(..., min_length=1),
    interval: str = Query("4h"),
    market: str = Query("crypto"),
    limit: int = Query(300, ge=60, le=1000),
) -> dict:
    if market == "crypto" and (symbol.startswith("^") or symbol.endswith(".NS") or "/" in symbol or symbol in ("NIFTY", "BANKNIFTY", "SENSEX", "INDIAVIX")):
        market = "nse_index" if (symbol.startswith("^") or symbol in ("NIFTY", "BANKNIFTY", "SENSEX", "INDIAVIX")) else ("forex" if "/" in symbol else "nse_eq")
    return get_candles(symbol, interval, market=market, limit=limit)


@app.get("/price-action")
def price_action_endpoint(
    symbol: str = Query(..., min_length=1),
    interval: str = Query("1h"),
    market: str = Query("crypto"),
    limit: int = Query(300, ge=60, le=1000),
) -> dict:
    """Full price action evaluation: support/resistance zones, candlestick patterns, liquidity sweeps, structure."""
    from .price_action import evaluate_price_action
    from .signal_service import _fetch_ohlcv
    df = _fetch_ohlcv(symbol, interval, limit, market)
    return evaluate_price_action(df)


@app.get("/db/status")
def db_status() -> dict:
    """Whether persistence is configured and reachable."""
    return {"enabled": db.enabled(), "reachable": db.ping()}


@app.get("/signals/recent")
def signals_recent(
    limit: int = Query(20, ge=1, le=200),
    strategy: str = Query("all"),
) -> dict:
    return {"signals": persistence.recent_signals(limit, strategy=strategy)}


@app.get("/trades")
def trades_history(
    result: str = Query("all"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    trade_size: float = Query(1000.0, ge=1.0, le=1_000_000.0),
    strategy: str = Query("core"),
) -> dict:
    """Paginated closed-trade history, filterable by result (all|wins|losses) and strategy (core|flash|all)."""
    return persistence.trade_history(result, limit, offset, trade_size, strategy=strategy)


@app.get("/flash/trades")
def flash_trades_history(
    result: str = Query("all"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    trade_size: float = Query(1000.0, ge=1.0, le=1_000_000.0),
) -> dict:
    """Paginated closed flash paper trades."""
    return persistence.trade_history(result, limit, offset, trade_size, strategy="flash")


@app.get("/trade")
def trade_detail(id: int = Query(..., ge=1)) -> dict:
    """Full detail for one signal/trade: levels, factors, thesis, and outcome."""
    t = persistence.get_trade(id)
    if t is None:
        raise HTTPException(status_code=404, detail="trade not found")
    return t


@app.get("/stats")
def stats(strategy: str = Query("core")) -> dict:
    """Learning-loop scoreboard: hit-rate + avg P&L over resolved outcomes."""
    return persistence.accuracy_stats(strategy=strategy)


@app.get("/performance")
def performance_report(
    trade_size: float = Query(1000.0, ge=1.0, le=1_000_000.0),
    include_shadow: bool = Query(False),
    strategy: str | None = Query(None),
) -> dict:
    """Ledger P&L: each closed trade's net return x trade_size, reconciled against the DB sum."""
    return performance.performance(trade_size=trade_size, include_shadow=include_shadow, strategy=strategy)


@app.get("/summary")
def summary_report(trade_size: float = Query(1000.0, ge=1.0, le=1_000_000.0)) -> dict:
    """Weekly / monthly / all-time trade + P&L summary and what self-learning changed."""
    return performance.summary(trade_size=trade_size)


@app.post("/resolve")
def resolve_now(max_signals: int = Query(50, ge=1, le=500)) -> dict:
    """Manually trigger the auto-outcome resolver (also runs on a schedule)."""
    return resolver.resolve_open_signals(max_signals=max_signals)


@app.post("/scan")
def scan_now(min_confidence: float | None = Query(None, ge=0, le=100)) -> dict:
    """Autonomously sweep popular pairs and log actionable signals (also runs on a schedule)."""
    return scanner.scan_once(min_confidence=min_confidence)


@app.get("/learning/status")
def learning_status() -> dict:
    """Champion weight profiles + resolved-outcome counts per regime + calibration + meta-model."""
    from . import calibration, meta_model
    status = learning.learning_status()
    status["calibration"] = calibration.calibration_status()
    status["meta_model"] = meta_model.status()
    return status


@app.post("/learning/train")
def learning_train() -> dict:
    """Train challenger weights per regime and promote any that beat the champion (gated)."""
    return learning.train_and_gate()


@app.post("/meta/train")
def meta_train() -> dict:
    """Train the meta-labeling model + evaluate the shadow->gating promotion gate (Blueprint §5)."""
    from . import meta_model
    return meta_model.train_and_gate()


@app.get("/investments/screen")
def investments_screen() -> dict:
    """Long-horizon holding shortlist: momentum 12-1, trend quality, Sharpe, drawdown, stability."""
    from . import investments
    return investments.screen()


@app.get("/investments/model")
def investments_model() -> dict:
    """Cross-asset momentum, inverse-vol weighted, 20% vol target (measured vs buy-and-hold)."""
    from . import investments
    return investments.allocation_model()


@app.get("/investments/rebalance")
def investments_rebalance(per_class: int = 6) -> dict:
    """The rebalancing engine — the most robust edge measured here, and it forecasts nothing."""
    from . import investments
    return investments.rebalance_model(per_class)


@app.get("/investments/books")
def investments_books() -> dict:
    """Basket vs trend hedge vs 50/50 blend: live targets + backtest computed from live history."""
    from . import allocation_books
    return allocation_books.model()


@app.get("/investments/books/paper")
def investments_books_paper() -> dict:
    """Forward paper ledger of the three allocation books (never back-filled)."""
    from . import allocation_books
    return allocation_books.paper_record()


@app.get("/nse/paper")
def nse_paper() -> dict:
    """NSE index RSI(2) pullback: live state, forward paper ledger, 12-year backtest."""
    from . import nse_paper as _nse
    return _nse.overview()


@app.get("/risk/exposure")
def risk_exposure() -> dict:
    """The live risk state: gross exposure, the ceiling, and the drawdown throttle.

    Position COUNT is not what limits the book — capital is. This is the number that decides
    whether a new setup can be taken, and how large.
    """
    from . import scanner, sizing
    book = scanner._book_state(force=True)
    b = book["budget"]
    tier = sizing.tier_for_equity(book["equity"])
    return {
        "equity_usd": book["equity"],
        "high_water_usd": book.get("high_water", book["equity"]),
        "book_equity_usd": book.get("book_equity", book["equity"]),
        "realized_usd": book.get("realized_usd"),
        "peak_realized_usd": book.get("peak_realized_usd"),
        "drawdown_pct": book.get("drawdown_pct"),
        "throttle_applied": book.get("throttle_applied", False),
        "open_positions": sum(book["per_market"].values()),
        "open_by_market": book["per_market"],
        "max_concurrent": tier["max_concurrent"],
        "class_cap": scanner._class_cap(),
        "open_notional_usd": b["open_notional_usd"],
        "gross_used": b["gross_used"],
        "gross_ceiling": b["gross_ceiling"],
        "throttle": b["throttle"],
        "budget_usd": b["budget_usd"],
        "remaining_usd": b["remaining_usd"],
        "can_open": b["remaining_usd"] > 0 and book["slots"] > 0,
    }


@app.get("/universe")
def universe_list(category: str | None = None, allocatable_only: bool = False,
                  crypto_limit: int = 150) -> dict:
    """Every instrument the system can see, across all five asset classes.

    `allocatable_only=true` hides the series that are visible but not ownable — yield indices,
    spot VIX, and non-G10 FX where the interest differential cancels the spot trend.
    """
    from . import universe
    cats = [c.strip() for c in category.split(",")] if category else None
    items = universe.catalog(cats, crypto_limit=crypto_limit, allocatable_only=allocatable_only)
    return {"counts": universe.counts(crypto_limit), "instruments": items}


@app.get("/universe/quote")
def universe_quote(symbol: str) -> dict:
    """Last price + daily change for any catalog symbol, whichever provider serves it."""
    from . import universe
    entry = universe.resolve(symbol)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"'{symbol}' is not in the universe")
    try:
        df = universe.fetch(symbol, "1d", 3)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    if df.empty:
        raise HTTPException(status_code=502, detail=f"no bars for {symbol}")
    px = float(df["close"].iloc[-1])
    prev = float(df["close"].iloc[-2]) if len(df) > 1 else px
    return {**entry, "price": px,
            "change_pct": round((px / prev - 1) * 100, 3) if prev else 0.0,
            "as_of": df.index[-1].isoformat()}


@app.get("/portfolio/allocation")
def portfolio_allocation(equity: float | None = None, days: int = 90) -> dict:
    """Target capital split across strategy sleeves (risk parity tilted by realized expectancy)."""
    from . import portfolio
    return portfolio.allocate(equity, days)


@app.get("/scanner/status")
def scanner_status() -> dict:
    """Outcome of the core scanner's most recent sweep (empty until the first sweep after boot)."""
    import time as _time
    last = dict(scanner.LAST_SCAN)
    if last.get("at"):
        last["age_minutes"] = round((_time.time() - last["at"]) / 60.0, 1)
    return {"enabled": settings.scanner_enabled,
            "interval_minutes": settings.scanner_interval_minutes, "last": last}


@app.get("/fund/status")
def fund_status(equity: float | None = None) -> dict:
    """Virtual fund allocation, Kelly risk tiers, beta exposure and cash reserve telemetry."""
    from . import portfolio, scanner, sizing
    book = scanner._book_state(force=True)
    tier = sizing.tier_for_equity(book["equity"])
    alloc = portfolio.allocate(equity or book["equity"], 90)
    return {
        "status": "operational",
        "equity_usd": book["equity"],
        "tier": tier["tier"],
        "max_concurrent": tier["max_concurrent"],
        "quarter_kelly_risk_usd": round(book["equity"] * 0.005, 2),
        "allocation": alloc,
    }


@app.get("/investments")
def investments_summary() -> dict:
    """Shorthand alias for long-term investments screening and allocation."""
    from . import investments
    return investments.screen()


@app.get("/market/nse-status")
def nse_status() -> dict:
    """Real-time NSE India market hours telemetry, IST clock, and live index quotes with PCR."""
    from . import market_hours
    from .data import nse_free, yahoo

    session = market_hours.get_market_session_state()

    # Live quotes. None when a feed fails — these used to fall back to invented prices
    # (Nifty 24,350, BankNifty 51,400, VIX 13.85) that the dashboard showed as real.
    q_nifty = yahoo.quote("^NSEI")
    q_bank = yahoo.quote("^NSEBANK")
    q_vix = yahoo.quote("^INDIAVIX")

    # Option chain. nseindia.com blocks most cloud IPs, so this is often unavailable in
    # production. It used to be replaced by a fabricated chain (PCR 1.05, max pain 24,350, call
    # wall 24,500, put floor 24,200); now it is reported as unavailable.
    chain: dict = {}
    chain_error = None
    try:
        chain = nse_free.fetch_index_option_chain("NIFTY") or {}
    except Exception as exc:  # noqa: BLE001
        chain_error = str(exc)[:200]
    if chain.get("is_synthetic"):
        # The adapter's fallback is a made-up chain (PCR pinned at 1.05, max pain = ATM strike).
        # Useful for offline tests, never for display or for a trading decision.
        chain, chain_error = {}, "NSE option chain unavailable (nseindia.com unreachable or closed)"

    return {
        **session,
        "nifty": q_nifty,
        "banknifty": q_bank,
        "india_vix": q_vix,
        "chain_available": bool(chain),
        "chain_error": chain_error,
        "pcr_oi": chain.get("pcr_oi"),
        "pcr_change_oi": chain.get("pcr_change_oi"),
        "atm_iv": chain.get("atm_straddle_iv"),
        "max_pain": chain.get("max_pain_strike"),
        "call_wall": chain.get("call_wall_strike"),
        "put_floor": chain.get("put_floor_strike"),
    }


@app.post("/flash/scan")
def flash_scan() -> dict:
    """Run the Flash Bot sweep: fast 5m/15m momentum, breakout and snap setups."""
    from . import flash
    return flash.scan()


@app.get("/flash/status")
def flash_status() -> dict:
    """Flash Bot state: record, what it has LEARNED, and progress toward real capital."""
    from . import flash
    from .config import settings as st
    return {
        "enabled": st.flash_enabled, "active": flash.is_enabled(),
        "paper": st.flash_paper_mode,
        "win_rate": flash.flash_win_rate(),
        "stats": flash.flash_stats(st.flash_perf_window_days),
        "window_days": st.flash_perf_window_days,
        "symbols": len(flash.FLASH_SYMBOLS), "intervals": flash.FLASH_INTERVALS,
        "learning": flash.learning_state(),
        "promotion": flash.promotion_status(),
    }


@app.get("/live/trades")
def live_trades(trade_size: float = 1000.0, strategy: str = Query("core")) -> dict:
    """Running trades marked to live price — unrealized P&L and progress to target."""
    return performance.live_trades(trade_size, strategy=strategy)


@app.get("/performance/by-strategy")
def performance_by_strategy(trade_size: float = 1000.0) -> dict:
    """Realized P&L split by strategy family (core vs flash) plus the combined total."""
    return performance.by_strategy(trade_size)


@app.post("/arb/funding-scan")
def arb_funding_scan() -> dict:
    """Scan for delta-neutral funding-carry opportunities, EV-gated after costs (Blueprint §6.1)."""
    from . import arb
    return arb.scan_funding_carry()


@app.post("/arb/triangular-scan")
def arb_triangular_scan() -> dict:
    """Scan the currency graph for a profitable triangular cycle after fees (Blueprint §6.2)."""
    from . import arb
    return arb.triangular_scan()


@app.post("/arb/solana-scan")
def arb_solana_scan() -> dict:
    """Solana DEX (Jupiter) vs Binance — on-chain price gaps, costed honestly."""
    from . import solana
    return solana.scan()


@app.post("/arb/solana-verify")
def arb_solana_verify(token: str = "SOL", usd: float = 1000.0) -> dict:
    """Executable A->B->A round trip — the only valid proof of an on-chain arb (quotes lie)."""
    from . import solana
    return solana.verify_round_trip_usd(token, usd) or {"error": "quote unavailable"}


@app.post("/arb/cross-scan")
def arb_cross_scan() -> dict:
    """Scan Binance vs Bybit for a profitable simultaneous cross-exchange trade (Blueprint §6.3)."""
    from . import arb
    return arb.cross_exchange_scan()


@app.get("/arb/opportunities")
def arb_opportunities(limit: int = 20) -> dict:
    """Recently logged positive-EV funding-carry + triangular opportunities."""
    from . import arb
    return {"opportunities": arb.recent_opportunities(limit)}


@app.get("/arb/alerts")
def arb_alerts(hours: int = 12) -> dict:
    """Positive-EV arbitrage opportunities caught in the last `hours` — the alert feed."""
    from . import arb
    return {"alerts": arb.active_alerts(hours)}


class OutcomeIn(BaseModel):
    signal_id: int
    result: str  # 'target' | 'stop' | 'timeout' | 'manual'
    pnl: float | None = None
    mfe: float | None = None
    mae: float | None = None
    bars_held: int | None = None


@app.post("/outcome")
def record_outcome(payload: OutcomeIn) -> dict:
    """Label a stored signal with what actually happened — fuel for the learning loop."""
    if not db.enabled():
        raise HTTPException(status_code=409, detail="persistence not configured")
    ok = persistence.record_outcome(
        payload.signal_id, payload.result,
        pnl=payload.pnl, mfe=payload.mfe, mae=payload.mae, bars_held=payload.bars_held,
    )
    if not ok:
        raise HTTPException(status_code=500, detail="failed to record outcome")
    return {"recorded": True, "signal_id": payload.signal_id}


@app.post("/trades/{signal_id}/close")
def close_trade(signal_id: int) -> dict:
    """Manually close an open trade at the live market price and lock in the profit/loss."""
    from datetime import datetime, timezone
    from . import costs, data
    if not db.enabled():
        raise HTTPException(status_code=409, detail="persistence not configured")
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            select s.id, s.symbol, coalesce(s.market,'crypto') market, s.interval, s.label,
                   s.entry, s.stop, s.target, s.created_at, s.as_of, s.atr
            from signals s
            where s.id = %s and not exists (select 1 from outcomes o where o.signal_id = s.id)
            """,
            (signal_id,),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Open trade {signal_id} not found or already closed")
    
    symbol, market, interval, label = row[1], row[2], row[3], row[4]
    entry = float(row[5])
    direction = resolver._direction(label)
    if not direction or entry <= 0:
        raise HTTPException(status_code=400, detail="Invalid trade direction or entry price")
    
    last_px = performance._last_price(symbol, market, interval)
    if last_px is None or last_px <= 0:
        raise HTTPException(status_code=502, detail=f"Cannot fetch live market quote for {symbol}")
    
    gross = (last_px - entry) / entry if direction == "long" else (entry - last_px) / entry
    atr_pct = (abs(float(row[10])) / entry) if row[10] else 0.02
    cost = costs.round_trip_cost(market, symbol, atr_pct, "taker")
    net_ret = gross - cost
    
    as_of = row[9]
    now = datetime.now(timezone.utc)
    secs = (now - as_of).total_seconds() if as_of else 0
    interval_sec = data.INTERVAL_SECONDS.get(interval, 14400)
    bars_held = max(1, int(secs / max(interval_sec, 60)))
    
    ok = persistence.record_outcome(
        signal_id, "manual_close", pnl=round(net_ret, 6),
        mfe=round(max(0.0, gross), 6), mae=round(min(0.0, gross), 6),
        bars_held=bars_held,
    )
    if not ok:
        raise HTTPException(status_code=500, detail="Failed to record closed trade outcome")
        
    pnl_usd = round(net_ret * settings.standard_trade_size_usd, 2)
    return {
        "success": True,
        "signal_id": signal_id,
        "symbol": symbol,
        "exit_price": last_px,
        "pnl_pct": round(net_ret * 100, 3),
        "pnl_usd": pnl_usd,
        "result": "manual_close",
    }


class TradingViewAlert(BaseModel):
    token: str
    ticker: str
    action: str
    price: float | None = None
    timeframe: str | None = None


@app.post("/webhook/tradingview")
def tradingview_webhook(payload: TradingViewAlert, x_signature: str | None = Header(default=None)) -> dict:
    """Stub: verify the shared secret, acknowledge. Full pipeline wired in Phase 3."""
    if not hmac.compare_digest(payload.token, settings.tradingview_webhook_secret):
        raise HTTPException(status_code=401, detail="invalid webhook token")
    return {
        "received": True,
        "ticker": payload.ticker.upper(),
        "action": payload.action,
        "note": "stub - factor engine + rationale wiring lands in Phase 3",
    }
