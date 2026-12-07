"""Autonomous signal scanner — the 'find signals & give signals' stage of the loop.

It sweeps a watchlist of popular crypto + forex pairs, computes the deterministic signal for each,
and LOGS the ones that are actionable (not Neutral, confidence >= threshold) with their entry/
stop/target. From there the existing pieces take over:

    scanner (find + give)  ->  persistence (log)  ->  resolver (verify)  ->  learning (self-improve)

Cost safety: scanning runs the DETERMINISTIC engine only (no LLM) and disables the per-symbol news
call (NewsAPI free tier is 100/day) — macro is cached, so a full sweep is a handful of cheap data
requests. The LLM debate stays on-demand in the UI. Duplicate bars are skipped so a 30-minute
cadence never re-logs the same 4h candle.
"""

from __future__ import annotations

import logging

from . import persistence
from .config import settings
from .signal_service import compute_signal

logger = logging.getLogger(__name__)

# WHAT THE SCANNER SWEEPS, and why it is no longer crypto-only.
#
# The old comment here said "focus > breadth" and swept 28 crypto pairs. That reasoning was half
# right and half backwards. It was right that forex showed no edge across ~190 trades. It was
# backwards about concentration: on 2026-07-28 the engine opened 18 correlated crypto longs and a
# single ~1.6% BTC dip stopped out every one of them on a day the market closed UP. Sweeping only
# crypto means the concurrency cap can only ever be filled with the SAME BET repeated.
#
# Breadth across asset classes is the fix, because it is the only way the cap's slots get filled
# with genuinely independent risk. Gold, the Nikkei, wheat and the 30-year bond do not all gap
# down when Bitcoin does. Every existing gate still applies unchanged — regime, direction,
# segment-conditioned calibration, drift, and the concurrency cap — so a class that cannot earn
# its keep gets priced out by its own realised record rather than by a hand-written exclusion.
#
# Forex is back in on the G10 crosses ONLY, and deliberately on probation: its losing record was
# measured while calibration pooled every segment into one curve (the bug that priced 70%-win
# crypto longs at 7-20% and froze the engine for weeks). Calibration is now conditioned on
# (market, direction, regime), so forex is priced on forex's own history. If it is still bad, the
# segment curve will say so and size it to nothing — which is the system working.
# ALL NON-CRYPTO CATEGORIES KILLED (2026-10-18) — forensic audit of 1,002 resolved trades.
#
# Forex: 177 trades, 24.8% WR, -1.48 total R. Every pair negative (EUR/USD -0.59R, GBP/USD
# -0.38R, USD/JPY -0.32R, XAU/USD -0.19R). Segment-conditioned calibration didn't save it.
#
# Commodities/indices: Only 7+1 trades total — insufficient sample to justify capital allocation.
# Re-evaluate after 50+ paper trades accumulate in these categories.
#
# The engine's measured alpha lives EXCLUSIVELY in crypto 4h longs and flash crypto bursts.
_SCAN_CATEGORIES = ()  # empty: crypto-only scanning


def scan_universe() -> dict[str, list[str]]:
    """market -> symbols, resolved live so new listings appear without a code change."""
    from . import universe
    out: dict[str, list[str]] = {}
    # Crypto: the deep end of the book only. A 15m-to-4h trade pays the spread against a small
    # move, so thin pairs are unwinnable regardless of signal quality.
    out["crypto"] = [c["symbol"] for c in universe.catalog(
        ["crypto"], crypto_limit=60, min_volume=universe.MIN_VOLUME_SCAN)
        if c["symbol"] not in _BLEEDER_SYMBOLS]
    # Non-crypto categories disabled (2026-10-18 audit). Forex/commodities/indices showed no
    # edge across 185 live trades. Only crypto is scanned until new evidence accumulates.
    # The code path is left intact but _SCAN_CATEGORIES is empty, so this is a no-op.
    categories = [c.strip() for c in settings.scanner_categories.split(",") if c.strip() and c.strip() != "crypto"]
    for cat in categories:
        if cat not in _SCAN_CATEGORIES:
            continue  # only scan categories with proven or plausible edge
        syms = [c["symbol"] for c in universe.catalog([cat], allocatable_only=True)]
        if syms:
            out[cat] = syms
    return out


# G10 majors + the most liquid crosses. Outside these, FX spot momentum is a carry illusion
# (see universe._fx_allocatable) and the spread widens far past what a 4h move can pay for.
_FX_PROBATION = frozenset({
    "EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "USD/CAD", "AUD/USD", "NZD/USD",
    "EUR/GBP", "EUR/JPY", "GBP/JPY", "AUD/JPY", "EUR/CHF", "EUR/AUD", "CAD/JPY", "CHF/JPY",
})

# FILUSDT REMOVED from bleeders (2026-10-18): 36 trades, 77.8% WR, +0.09R — proven profitable.
# BTCUSDT NOT bleeder-listed but gets 50% size reduction via _SIZE_DAMPENED (marginal: -0.05R on 38 trades).
_BLEEDER_SYMBOLS = frozenset({
    "UNIUSDT", "ARBUSDT", "OPUSDT", "SEIUSDT", "RUNEUSDT", "APTUSDT", "TIAUSDT",
    "PEPEUSDT", "1000PEPEUSDT", "BONKUSDT", "FLOKIUSDT", "SHIBUSDT", "BOMEUSDT", "MEMEUSDT",
})

# Symbols with marginal or thin performance — trade at reduced size, not eliminated.
_SIZE_DAMPENED = frozenset({"BTCUSDT"})
_SIZE_DAMPEN_MULT = 0.50  # 50% of normal position size

# Kept as the static fallback for tests and for when the venue/catalog is unreachable.
# Refined to liquid, proven performers; chronic fee/wick bleeders removed.
POPULAR: dict[str, list[str]] = {
    "crypto": [
        "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "ADAUSDT", "AVAXUSDT",
        "DOGEUSDT", "LINKUSDT", "LTCUSDT", "DOTUSDT", "NEARUSDT", "ATOMUSDT", "ETCUSDT",
    ],
}
# CORE engine scans crypto 4h ONLY. Measured across 1,002 trades: crypto 4h longs are the single
# profitable segment (weak_trend +0.63R, range +0.37R, high_vol +0.08R). Crypto 1h core showed
# -0.13R to -0.15R across all regimes. Non-crypto categories are disabled (see _SCAN_CATEGORIES).
SCAN_INTERVALS: dict[str, list[str]] = {
    "crypto": ["4h"],
}

_ACTIONABLE = {"Buy", "Strong Buy", "Sell", "Strong Sell"}


_book_cache: tuple[float, dict] | None = None
_BOOK_TTL = 20.0     # seconds; a sweep computes hundreds of signals and the book barely moves


def _book_state(force: bool = False) -> dict:
    """What the live book currently holds: count per class, total notional, and equity room.

    Position COUNT was never the real constraint — measured over 23,487 replayed trades, raising
    the count cap from 6 to 30 changed the equity curve by nothing at all, because capital runs
    out first. NOTIONAL is the constraint, and until 2026-08-02 nothing measured it: the live book
    was carrying $16,160 of exposure on $1,000 of equity (16.2x) while every position individually
    "only risked 2%".
    """
    global _book_cache
    import time as _time
    now = _time.time()
    if not force and _book_cache and now - _book_cache[0] < _BOOK_TTL:
        return _book_cache[1]

    from . import db, sizing
    equity = settings.account_equity_usd
    cap = sizing.tier_for_equity(equity)["max_concurrent"]
    if not db.enabled():
        return {"slots": 99, "per_market": {}, "open_notional": 0.0,
                "budget": sizing.exposure_budget(equity, 0.0), "equity": equity}
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                """select coalesce(s.market, 'crypto') as mkt, count(*),
                          coalesce(sum(
                              case when s.entry is not null and s.stop is not null
                                        and abs(s.entry - s.stop) > 0
                                   then least(%s * %s, (%s * %s) / (abs(s.entry - s.stop) / abs(s.entry)))
                                   else 0 end), 0)
                   from signals s
                   where not s.shadow and s.entry is not null and s.label <> 'Neutral'
                     and not exists (select 1 from outcomes o where o.signal_id = s.id)
                     and s.created_at > now() - interval '30 days'
                   group by 1""",
                (equity, settings.max_position_leverage, equity, settings.risk_per_trade_pct / 100.0),
            )
            rows = cur.fetchall()
    except Exception:
        # Cannot verify exposure -> add no risk. Failing closed is the only safe direction here.
        return {"slots": 0, "per_market": {}, "open_notional": 0.0,
                "budget": sizing.exposure_budget(equity, equity * 99, None, 99.0),
                "equity": equity}

    per_market = {str(r[0]): int(r[1]) for r in rows}
    # Weight each class's notional by how hard it can gap, so the ceiling means the same thing
    # ("what a gap can take from me") whether the position is Bitcoin or a Treasury future.
    open_notional = float(sum(float(r[2]) * sizing.gap_weight(str(r[0])) for r in rows))
    raw_notional = float(sum(float(r[2]) for r in rows))
    # Heat = what the whole book loses if every open position stops out. Each position was sized
    # to risk risk_per_trade_pct, so heat is simply that times the number of open positions.
    open_heat = sum(per_market.values()) * (settings.risk_per_trade_pct / 100.0)
    dd = _book_drawdown(equity)
    state = {
        "slots": max(0, cap - sum(per_market.values())),
        "per_market": per_market,
        "open_notional": open_notional,
        "raw_notional": raw_notional,
        "open_heat": open_heat,
        # Drawdown brake deliberately NOT applied (user decision 2026-12-07): high_water=None
        # makes the throttle 1.0. The true drawdown is still measured and reported below.
        "budget": sizing.exposure_budget(equity, open_notional, None, open_heat),
        "equity": equity,
        **dd,
    }
    _book_cache = (now, state)
    return state


def _book_drawdown(equity: float) -> dict:
    """The core book's realised curve in DOLLARS: account + each closed trade's net return x trade size.

    This used to add raw return fractions (0.0022) to a dollar equity ($1,000), so a book that had
    given back $884 from a +$1,822 peak reported a 0.09% drawdown. Now in one unit, matching
    app/performance.py::trade_usd. Reported only: the drawdown brake is not applied (see caller).
    """
    from . import db
    from .performance import trade_usd
    size = settings.standard_trade_size_usd
    out = {"high_water": round(equity, 2), "book_equity": round(equity, 2), "realized_usd": 0.0,
           "peak_realized_usd": 0.0, "drawdown_pct": 0.0, "throttle_applied": False}
    try:
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                """select o.pnl from outcomes o join signals s on s.id = o.signal_id
                   where not s.shadow and o.pnl is not null order by o.resolved_at"""
            )
            pnls = [float(r[0]) for r in cur.fetchall()]
    except Exception:
        return out
    running = peak = 0.0
    for p in pnls:
        running += trade_usd(p, size)
        peak = max(peak, running)
    book, hw = equity + running, equity + peak
    out.update({"high_water": round(hw, 2), "book_equity": round(book, 2),
                "realized_usd": round(running, 2), "peak_realized_usd": round(peak, 2),
                "drawdown_pct": round((book / hw - 1.0) * 100, 2) if hw > 0 else 0.0})
    return out


def _class_cap() -> int:
    """Most positions any ONE asset class may hold at once.

    The global cap limits total risk. This limits CORRELATED risk, which is the thing that
    actually hurt: on 2026-07-28 eighteen crypto longs went on together and one ~1.6% BTC dip
    stopped out every one of them. Checked again on 2026-08-02, all six available slots had
    gone to crypto longs opened within the same two hours — the same shape, just capped smaller.
    Holding a class to half the book forces the rest of the slots onto instruments that do not
    share a driver. This REALLOCATES risk rather than adding any: the global cap is untouched.
    """
    from . import sizing
    cap = sizing.tier_for_equity(settings.account_equity_usd)["max_concurrent"]
    return max(1, (cap + 1) // 2)


# Last sweep's outcome, so the dashboard can tell "quiet because nothing qualified" apart from
# "quiet because every candidate crashed" — the two looked identical for five weeks in late 2026.
LAST_SCAN: dict = {}


def scan_once(min_confidence: float | None = None) -> dict:
    """Run one sweep and remember its outcome for /scanner/status."""
    import time as _time
    started = _time.time()
    try:
        out = _scan_once(min_confidence)
    except Exception as exc:  # noqa: BLE001 - recorded, then re-raised for the job logger
        LAST_SCAN.clear()
        LAST_SCAN.update({"ok": False, "at": started, "error": repr(exc)[:300]})
        raise
    LAST_SCAN.clear()
    LAST_SCAN.update({"ok": True, "at": started, "duration_s": round(_time.time() - started, 1),
                      **{k: out.get(k) for k in ("scanned", "errors", "emitted", "blocked",
                                                 "silence_reasons", "error_samples")}})
    return out


def _scan_once(min_confidence: float | None = None) -> dict:
    """Sweep popular pairs, log actionable signals, return a summary of what was emitted."""
    threshold = settings.scanner_min_confidence if min_confidence is None else min_confidence
    scanned = 0
    errors = 0
    error_samples: list[str] = []
    reasons: dict[str, int] = {}
    emitted: list[dict] = []

    # CONCENTRATION CAP — the lesson from 2026-07-28. The engine opened 14 correlated crypto longs
    # inside two hours; a single ~1.6% BTC dip stopped out ALL of them, even though the market
    # closed UP that day. The direction was right; the position count was the failure. Crypto pairs
    # are ~0.8+ correlated, so N simultaneous longs is not N bets — it is one bet sized N times.
    # sizing.TIERS already declared max_concurrent and nothing ever enforced it. It does now.
    book = _book_state()
    room, open_by_market, budget = book["slots"], book["per_market"], book["budget"]
    class_cap = _class_cap()
    if room <= 0:
        return {"scanned": 0, "errors": 0, "emitted": 0, "min_confidence": threshold,
                "signals": [], "open_by_market": open_by_market, "exposure": budget,
                "blocked": "position cap reached — already at max concurrent risk"}
    if budget["binding"] is not None:
        # Name the constraint that actually bit. "Exposure budget spent" was ambiguous, and when
        # the engine sat idle for 104 hours it gave no way to tell whether that was correct
        # behaviour or a deadlock.
        why = {"heat": (f"risk budget spent — {budget['heat_used_pct']:.1f}% of equity is already "
                        f"at risk against a {budget['heat_cap']*100:.1f}% cap"),
               "gross": (f"exposure ceiling — {budget['gross_used']:.2f}x gross against a "
                         f"{budget['gross_ceiling']:.1f}x ceiling"),
               "both": (f"both limits reached — {budget['heat_used_pct']:.1f}% heat and "
                        f"{budget['gross_used']:.2f}x gross")}[budget["binding"]]
        if budget["throttle"] < 1.0:
            why += f", throttled to {budget['throttle']:.0%} by drawdown"
        return {"scanned": 0, "errors": 0, "emitted": 0, "min_confidence": threshold,
                "signals": [], "open_by_market": open_by_market, "exposure": budget,
                "blocked": why}

    try:
        sweep = scan_universe()
    except Exception:
        sweep = POPULAR          # catalog unreachable — fall back to the proven core

    # ROUND-ROBIN the asset classes instead of finishing one before starting the next. The sweep
    # halts the moment the concurrency cap fills, so scanning class-by-class would hand every slot
    # to crypto again and rebuild the exact correlation risk that breadth is here to fix. Taking
    # one symbol from each class in turn means the cap gets spent on independent bets.
    queues = [list(syms) for syms in sweep.values() if syms]
    markets = [m for m, syms in sweep.items() if syms]
    ordered: list[tuple[str, str]] = []
    for depth in range(max((len(q) for q in queues), default=0)):
        for market, queue in zip(markets, queues):
            if depth < len(queue):
                ordered.append((market, queue[depth]))

    by_market: dict[str, int] = {}
    held: dict[str, int] = dict(open_by_market)   # already-open positions count against the class cap
    remaining = budget["remaining_usd"]           # notional still available across the whole sweep
    heat_left = budget["heat_remaining"]          # risk still available across the whole sweep
    per_trade_heat = settings.risk_per_trade_pct / 100.0
    for market, symbol in ordered:
        if len(emitted) >= room:
            break             # cap reached — stop adding risk, whatever is left unscanned
        if remaining <= 0 or heat_left < per_trade_heat:
            break             # capital or risk budget, not slots, is what actually ran out
        if held.get(market, 0) >= class_cap:
            continue          # this class is full; its remaining slots belong to other drivers
        for interval in SCAN_INTERVALS.get(market, ["4h"]):
            scanned += 1
            try:
                sig = compute_signal(symbol, interval, market=market, with_news=False)
            except Exception as exc:
                # Never swallow silently: a config typo once crashed every candidate for 5 weeks
                # and the dashboard called it "quiet by design".
                errors += 1
                if len(error_samples) < 5:
                    error_samples.append(f"{symbol} {interval}: {exc!r}"[:200])
                logger.exception("core scan failed for %s %s", symbol, interval)
                continue
            if persistence.signal_exists(sig["symbol"], interval, sig["as_of"]):
                continue  # already logged this bar (live or shadow)

            if sig["label"] not in _ACTIONABLE or sig["confidence"] < threshold:
                why = sig.get("silence_reason") or (
                    "below_min_confidence" if sig["label"] in _ACTIONABLE else "neutral")
                reasons[why] = reasons.get(why, 0) + 1
                continue  # silenced — the engine only logs setups it would actually trade
            if len(emitted) >= room:
                break     # concurrency cap reached mid-sweep — stop adding correlated risk
            if held.get(market, 0) >= class_cap:
                break     # per-class cap — leave the rest of the book for uncorrelated drivers

            # What this position would actually cost the book in NOTIONAL, not in "2% risk".
            lv = sig["levels"]
            entry, stop = lv.get("entry"), lv.get("stop")
            want = 0.0
            if entry and stop and abs(float(entry)) > 0:
                stop_frac = abs(float(entry) - float(stop)) / abs(float(entry))
                # Strict safety bounds:
                # 1. Reject setups with stop distance wider than max_stop_loss_pct (e.g. > 6.0%)
                max_stop_allowed = getattr(settings, "max_stop_loss_pct", 6.0) / 100.0
                if stop_frac > max_stop_allowed:
                    continue
                # 2. Reject sub-cent micro tokens from core swings to prevent decimal quantization traps
                min_nominal_px = getattr(settings, "min_token_nominal_price", 0.001)
                if market == "crypto" and abs(float(entry)) < min_nominal_px:
                    continue
                if stop_frac > 0:
                    want = (book["equity"] * settings.risk_per_trade_pct / 100.0) / stop_frac
                    if symbol.upper() in _SIZE_DAMPENED:
                        want *= _SIZE_DAMPEN_MULT
                    want = min(want, book["equity"] * settings.max_position_leverage)
            if want > remaining:
                # Take a SMALLER position rather than skipping a good setup. This is exactly what
                # lets the count cap be generous while the capital ceiling stays hard.
                want = remaining
            if want <= 0:
                break

            sid = persistence.log_decision(sig)
            remaining -= want
            heat_left -= per_trade_heat
            by_market[market] = by_market.get(market, 0) + 1
            held[market] = held.get(market, 0) + 1
            emitted.append({
                "id": sid, "symbol": sig["symbol"], "market": market, "interval": interval,
                "label": sig["label"], "confidence": sig["confidence"], "regime": sig.get("regime"),
                "entry": lv["entry"], "stop": lv["stop"], "target": lv["target"],
                "notional_usd": round(want, 2),
            })

    return {
        "scanned": scanned, "errors": errors, "emitted": len(emitted),
        "error_samples": error_samples, "silence_reasons": reasons,
        "min_confidence": threshold, "signals": emitted,
        "universe": {m: len(s) for m, s in sweep.items()},
        "emitted_by_market": by_market,
        "open_by_market": held,
        "class_cap": class_cap,
        "exposure": {**budget, "remaining_after_sweep_usd": round(remaining, 2)},
    }
