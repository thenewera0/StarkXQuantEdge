"""Environment-backed settings. Nothing here is required for the Phase 1a backtest core."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "local"
    # Comma-separated allowed origins for CORS (add your Vercel URL in production).
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # Webhook (Phase 0 stub)
    tradingview_webhook_secret: str = "changeme-shared-secret"

    # LLM reasoning (OpenRouter). Strong model = bull/bear/risk debate (quality matters);
    # cheap model = the per-signal rationale (simple narration, ~5-10x cheaper).
    openrouter_api_key: str = ""
    openrouter_model_strong: str = "openrouter/auto"
    openrouter_model_cheap: str = "openai/gpt-4o-mini"

    # Forex / US markets / global indicators
    twelvedata_api_key: str = ""
    alphavantage_api_key: str = ""

    # News
    newsapi_key: str = ""

    # Crypto reference / macro (deferred wiring)
    coinmarketcap_api_key: str = ""
    coinapi_key: str = ""
    freecryptoapi_key: str = ""

    # On-chain (CryptoQuant) — best-effort; on-chain family neutral if endpoints not accessible
    cryptoquant_api_key: str = ""

    # Risk geometry (Confluence Engine L5)
    risk_per_trade_pct: float = 0.75      # account % risked per trade
    max_position_leverage: float = 1.0    # cap single-position notional to 1.0x equity to prevent sub-0.1% stop blowouts
    min_reward_risk: float = 1.5          # hard RR gate; below this, no actionable signal
    conviction_floor: float = 18.0        # |composite| below this = no trade (silence). Lowered so
                                          # more real setups reach the EV gate (which is the real filter).

    # EV gate (Blueprint v2 §2.6): a setup trades only if its calibrated expected value clears a
    # threshold AFTER modelled costs. EV = p*R - (1-p) - cost_in_R, where p is the isotonic-
    # calibrated P(win) and R the reward:risk. min_ev_r=0.0 = "don't take negative-EV bets"
    # (tighter per-tier thresholds arrive with the capital engine in P2).
    ev_gate_enabled: bool = True
    min_ev_r: float = 0.0

    # Section 115BBH & GST tax-aware EV gate (Phase 5)
    tax_ev_gate_enabled: bool = False
    tax_ev_mode: str = "115bbh_scenario_a"
    tax_min_ev_r: float = 0.10

    # Meta-labeling model (Blueprint v2 §5). Frozen in SHADOW mode during audit: its P(win) is computed and
    # logged on every signal, but does NOT feed the EV gate until out-of-fold CV calibration is implemented.
    meta_gate_enabled: bool = False  # frozen shadow-only mode; prevents in-sample PAVA distortion from driving EV
    meta_retrain_days: int = 2       # meta-model re-evaluation cadence (fast; shadow-learning feeds it)

    # Self-calibration monitor (Blueprint v2 §4.6): shrink size when the calibrated probabilities
    # stop matching outcomes (rolling Brier worse than the base rate). "Knows when it doesn't know."
    # Restored 2026-12-04: commit 706f52c deleted this line by accident, so every core candidate
    # that cleared the conviction floor raised AttributeError in sizing and the scanner silently
    # skipped it — zero core signals from 2026-10-27 to 2026-12-04.
    calibration_monitor_enabled: bool = True

    # Geometry Invariants Hardening (Phase 7.1)
    enforce_geometry_invariants: bool = False  # Behind flag: validates trade levels against geometry anomalies
    min_stop_distance_pct: float = 0.0025      # Reject micro stops < 0.25% (prevents leverage traps)

    # --- Phase 0 & 0.6: Institutional Measurement & Fee Rehabilitation Flags ---
    live_trading_enabled: bool = False  # R7 hard rule: paper-only; live trading permanently blocked
    resolver_same_bar_rule: str = "stop_first"  # "stop_first" resolves same-candle dual touch conservatively as STOP
    fee_spot_maker_bps: float = 10.0
    fee_spot_taker_bps: float = 10.0
    fee_perp_maker_bps: float = 2.0
    fee_perp_taker_bps: float = 5.0
    fee_maker_bps: float = 2.0
    fee_taker_bps: float = 5.0
    stop_extra_slippage_bps: float = 3.0

    # Phase 0.6.4 / 0.6.5: Sizing mode and evaluation entry mode
    sizing_mode: str = "kelly"  # "kelly" or "flat_risk"
    flat_risk_pct: float = 0.50
    primary_entry_mode: str = "hybrid"

    calibration_min_trades: int = 20
    calibration_size_floor: float = 0.4

    # Drift detection -> automatic de-risk (Blueprint v2 §4.2). Page-Hinkley on the per-trade R
    # sequence; on a downward expectancy shift, raise the EV floor and cut size until the bad run
    # ages out of the trailing window (auto-recovery).
    drift_enabled: bool = True
    drift_window_trades: int = 80      # trailing window the PH test runs over
    drift_window_days: int = 10        # AND only recent trades count, so drift recovers when idle
    drift_min_trades: int = 20         # need this many resolved trades before trusting the test
    drift_delta: float = 0.1           # tolerated drift magnitude (R) before accumulating
    drift_lambda: float = 3.0          # PH detection threshold (cumulative R of downward deviation)
    drift_ev_floor: float = 0.4        # §4.2: RAISE the EV floor TO this level while drifting (not additive)
    drift_size_mult: float = 0.5       # cut advised size while drifting

    # Global circuit breaker (§4 safety rails): halt new signals for the cooldown window if realized
    # R over the last N hours falls below the floor. Rolls off automatically.
    circuit_breaker_enabled: bool = True
    circuit_breaker_r: float = -3.0
    circuit_window_hours: int = 24
    circuit_min_trades: int = 5        # don't trip on a tiny sample

    # Range-fade family (Blueprint v2 §2.2 / §3.3). In a range regime the engine fades extremes
    # (targets the mean), so it uses a looser RR floor (fades win often but small) and only fires
    # when the measured Ornstein-Uhlenbeck reversion half-life is short enough that the range is
    # genuinely mean-reverting (not drifting/breaking out).
    min_reward_risk_range: float = 1.0
    range_max_halflife_bars: float = 24.0

    # Regime filter (Confluence Engine L1 gate): only trade trend regimes; stand down in
    # range / high_vol / squeeze where the live per-regime P&L is negative.
    regime_filter_enabled: bool = True
    # Data-driven upgrade: only trade regimes with PROVEN positive expectancy from live outcomes.
    # Thin regimes (< min_sample) fall back to the trend-only default; proven-losing regimes are
    # dropped automatically. This is the self-improving loss-cutting gate.
    regime_perf_gate_enabled: bool = True
    regime_perf_min_sample: int = 12
    regime_perf_window_days: int = 30  # 30d window holds ~36 trades -> gate actively reacts to regime PnL

    # Per-direction performance gate: stop trading a direction (long/short) with proven negative
    # expectancy over a rolling window; re-enables automatically as the losing trades age out
    # of the window (auto re-exploration) or it turns profitable again.
    direction_perf_gate_enabled: bool = True
    direction_perf_min_sample: int = 6
    direction_perf_window_days: int = 90


    # Per-symbol performance gate: pause any symbol with proven negative expectancy (e.g. forex
    # pairs that lack derivatives/on-chain data and lose). Re-tests as losing trades age out.
    symbol_perf_gate_enabled: bool = True
    symbol_perf_min_sample: int = 12
    # WAS 5 DAYS AND THEREFORE DEAD: at current trade frequency no symbol ever reached 12 resolved
    # trades inside a 5-day window, so this gate could never block anything. Measured over 30 days
    # it has real evidence to act on (e.g. SOL 33% hit / -$26, DOGE 35% / -$25, while ADA runs 81%).
    symbol_perf_window_days: int = 30

    # --- Limit-order (maker) entry --------------------------------------------------------
    # Measured worth +0.34pp/trade on the core crypto long book purely from not crossing the
    # spread. The catch is that a resting order only fills if price comes to it, so setups that
    # run away are never entered — and those skew toward winners. Offset and expiry are the two
    # knobs on that trade-off; both are MEASURED in scripts.research_limit_orders, not guessed.
    limit_orders_enabled: bool = True
    # MEASURED optimum over 14,047 signals x 15 configurations (scripts.research_limit_orders).
    # Limit beat market entry in EVERY cell tested (+0.31 to +0.39pp per signal), which is a
    # plateau rather than a lucky cell. Best: 0.20 ATR / 2 bars -> 78.8% fill, and it flips the
    # unconditional population from -0.3822% to +0.0098% per signal.
    #   larger offset  -> better fill price, LOWER fill rate (0.50 ATR fills only 50%)
    #   longer expiry  -> higher fill rate, but fills later and worse (edge decays with expiry)
    limit_offset_atr: float = 0.20     # rest this many ATR below the close (long) / above (short)
    limit_expiry_bars: int = 2         # cancel if unfilled after this many bars

    # --- PARTIAL PROFIT TAKING ------------------------------------------------------------
    # Answers the "profit shows unrealised but never books" problem, measured: across 345 live
    # trades the book reached +526.8% of cumulative PEAK unrealised and booked +91.0% — a 17.3%
    # capture rate, 435.7 percentage points given back.
    #
    # Booking HALF the position at a small profit and letting the rest run to target is the only
    # exit change that helps. Measured over 16,338 signals on the current config (long-only 4h,
    # limit entry, maker cost):
    #     book half at 0.05R  +0.129pp     0.20R  +0.242pp  <- peak
    #                  0.10R  +0.187pp     0.25R  +0.220pp
    #                  0.15R  +0.242pp     0.35R  +0.171pp
    # A clean inverted-U with falloff on BOTH sides, so it is a real optimum rather than a
    # degenerate "exit immediately". Holds out of sample: +0.296pp in-sample, +0.107pp out.
    #
    # What does NOT work, measured on the same signals — do not re-litigate without new evidence:
    #     stop to breakeven after +0.5R   -0.365pp   (hit rate collapses to 5.1%)
    #     trail 1.0 ATR once +1R          -0.276pp
    #     trail 1.5 ATR once +1R          -0.316pp
    # Both die the same way: crypto retraces through the moved stop and the trade never gets to
    # finish. The giveback is mostly trades that never worked (68% of stops never reached +0.5%
    # unrealised), not winners reversing — which is why tightening the stop cannot recover it.
    partial_book_enabled: bool = True
    partial_book_at_r: float = 0.20     # book when the trade is this many R in profit (0.20R peak)
    partial_book_fraction: float = 0.5  # take half off


    # Performance / P&L (fixed notional per trade for the paper track record)
    standard_trade_size_usd: float = 1000.0

    # Capital-adaptive sizing (Blueprint v2 §7). The operator's actual equity drives the tier,
    # Kelly+ruin sizing, and the per-tier EV threshold. The paper track still uses the fixed
    # notional above for comparability; this only sets the RECOMMENDED size shown per signal.
    account_equity_usd: float = 1000.0
    min_notional_usd: float = 5.0
    tier_ev_gate_enabled: bool = True   # use the tier's EV threshold as the EV floor

    # Multiplicative-weights (Hedge) strategy allocator (Blueprint v2 §4.3): shift capital toward
    # whichever strategy family (trend / range-fade) is currently paying, with a floor so none dies.
    allocator_enabled: bool = True
    allocator_window_days: int = 14
    allocator_halflife_days: float = 7.0
    allocator_eta: float = 1.5          # Hedge learning rate on decayed mean R
    allocator_min_trades: int = 8       # a family needs this many trades before it can tilt
    allocator_floor: float = 0.05       # min weight per family (never fully starve one)
    allocator_max_mult: float = 1.8     # cap on a family's size multiplier

    # Supabase / Postgres (Phase 3 persistence)
    supabase_url: str = ""
    supabase_publishable_key: str = ""
    supabase_service_role_key: str = ""
    # Direct Postgres connection string used for server-side writes + migrations.
    database_url: str = ""

    # Auto-outcome resolver (Phase 3 learning loop)
    resolver_enabled: bool = True
    resolver_interval_minutes: int = 15
    resolver_max_hold_bars: int = 48

    # Autonomous signal scanner
    scanner_enabled: bool = True
    lab_enabled: bool = True              # StarkX Lab paper sandbox jobs (bar close, resolver, daily)
    paper_books_enabled: bool = True      # daily forward paper ledger: basket / trend / blend
    nse_paper_enabled: bool = True        # NSE index RSI(2) pullback paper ledger (app/nse_paper.py)
    scanner_interval_minutes: int = 30
    scanner_min_confidence: float = 45.0   # don't double-filter: the EV gate already vetted it
    scanner_categories: str = ""           # Non-crypto categories killed (2026-10-18 audit: forex -1.48R bleed, commodities/indices thin)
    max_stop_loss_pct: float = 6.0         # Strict safety cap: reject any setup where stop-loss distance exceeds 6.0% (prevents meme wipeouts)
    min_token_nominal_price: float = 0.001 # Exclude sub-penny micro tokens (< $0.001) from core swings (eliminates PEPE/SHIB rounding traps)

    # --- Portfolio allocation across sleeves (app/portfolio.py) -----------------------------
    portfolio_cash_floor: float = 0.25    # always hold dry powder
    portfolio_max_weight: float = 0.40    # no sleeve can be a single point of failure
    portfolio_min_trades: int = 25        # below this a sleeve only gets a starter allocation

    # --- Short qualification (app/shorts.py) ------------------------------------------------
    # Derived from 321 live outcomes: shorts lost in EVERY regime (8-23% hit) while longs won in
    # the same regimes (51-66%) — they were counter-trend shorts in a dip-buying tape. A short now
    # has to prove it is an actual downtrend before it may fire.
    short_gate_enabled: bool = True
    short_min_conviction: float = 52.0    # winning shorts scored 52-69; losers 31-49
    short_min_funding: float = 0.0        # want crowded LONGS to flush, not an already-short crowd
    crypto_long_only: bool = True         # Live record: crypto longs hit 60.2% / +$2,025, shorts hit 4.4% / -$871

    # --- Flash Bot: fast 5m/15m/1h scalper, its own strategy family + P&L ---------------------
    flash_enabled: bool = True
    flash_paper_mode: bool = True          # Paper tracking mode by default for safety
    flash_interval_minutes: int = 5        # scan cadence
    flash_stop_atr: float = 1.25           # scalp stop distance = 1.25x ATR (gives noise clearance so normal wicks don't hit stops)
    flash_rr: float = 2.0                  # target = 2.0x stop (restores healthy >1.5x payoff ratio proven in 432 backtest)
    flash_min_ev_r: float = 0.0            # must be positive-EV after cost
    flash_min_atr_pct: float = 0.008       # dead tape below ~0.8% ATR cannot clear a round trip
    flash_min_cvd_z: float = 0.35          # require real taker aggression, not drift
    flash_long_only: bool = False          # False allows proven burst shorts (n=92, 76.1% WR, +0.11R); non-burst shorts gated in flash.py
    flash_min_cost_multiple: float = 3.5   # target distance must be >= this x round-trip cost
    flash_execution: str = "maker"
    flash_limit_offset_atr: float = 0.15   # resting limit order offset to secure maker fee advantage
    flash_partial_book_at_r: float = 1.25  # take partial at +1.25R so runners have room to hit full 2.0R target
    flash_partial_book_fraction: float = 0.35 # take 35% off, leaving 65% for target runner
    flash_vol_expansion: float = 1.10      # volume vs its 20-bar average for a burst (calibrated to let setups breathe)
    flash_breakout_bars: int = 15          # N-bar extreme for the breakout trigger
    flash_snap_stretch: float = 0.0035     # VWAP distance that counts as stretched
    flash_max_hold_bars: int = 18          # 18-bar max hold (stops scalps lingering into stale chop)
    flash_risk_pct: float = 0.35           # advised risk per flash trade (smaller than core)
    flash_prior_win_rate: float = 0.50     # empirical prior
    flash_perf_window_days: int = 7
    flash_perf_min_sample: int = 20

    # Risk & Concurrency Guards (protects against correlated multi-token wipeouts & overbought chasing)
    flash_max_open_trades: int = 3          # Max concurrent open flash trades (prevents 8-altcoin simultaneous drawdowns)
    flash_max_open_same_direction: int = 2  # Max concurrent trades in same direction (e.g. max 2 Longs)
    flash_max_rsi_long: float = 68.0        # Anti-chasing ceiling: never buy when RSI > 68 (exhaustion tops)
    flash_min_rsi_short: float = 32.0       # Anti-chasing floor: never short when RSI < 32 (oversold bottoms)
    flash_max_vwap_stretch_pct: float = 0.025 # Anti-chasing: max 2.5% distance from VWAP (eliminates blow-off chasing)
    flash_btc_trend_filter: bool = True     # Check BTC 1h trend to avoid buying altcoins into a falling market


    # Flash self-learning: the bot narrows to what its OWN outcomes prove, using the same gate
    # pattern that created the core engine's edge (per-kind / per-symbol / per-interval).
    # Thin buckets keep exploring; proven-negative buckets are dropped until they age out.
    flash_learn_enabled: bool = True
    flash_learn_window_days: int = 21
    flash_learn_min_sample: int = 20       # evidence needed before a bucket can be blocked
    # Graduation from paper to real capital — decided purely by its own realized record.
    flash_promote_min_trades: int = 120
    flash_promote_min_hit: float = 0.40

    # Funding-carry arbitrage detector (Blueprint v2 §6.1). Delta-neutral funding harvest, gated on
    # expected funding (AR(1) forecast) minus round-trip cost of both legs. Detection only.
    arb_funding_enabled: bool = True
    arb_horizon_periods: int = 9        # 8h funding periods to hold (~3 days)
    arb_spot_taker: float = 0.001       # spot taker fee per fill
    arb_perp_taker: float = 0.0004      # perp taker fee per fill
    arb_buffer: float = 0.0005          # safety buffer above breakeven
    arb_min_history: int = 20           # min funding-history points to fit AR(1)
    # Widened universe — thinner alts spike harder, so more chances to catch a real funding window.
    arb_symbols: str = ("BTCUSDT,ETHUSDT,SOLUSDT,BNBUSDT,XRPUSDT,ADAUSDT,DOGEUSDT,AVAXUSDT,"
                        "LINKUSDT,LTCUSDT,DOTUSDT,TRXUSDT,ATOMUSDT,UNIUSDT,NEARUSDT,APTUSDT,"
                        "ARBUSDT,OPUSDT,FILUSDT,INJUSDT,SUIUSDT,SEIUSDT,TIAUSDT,AAVEUSDT")

    # Solana DEX <-> CEX arbitrage detector (app/solana.py). Detection only.
    solana_arb_enabled: bool = True
    solana_dex_fee: float = 0.0025      # typical Solana AMM pool fee
    solana_cex_fee: float = 0.001       # Binance taker
    solana_network_fee: float = 0.0002  # gas + priority, as a fraction of a typical clip
    solana_buffer: float = 0.0005       # must clear this to count as an opportunity
    # Gross spread that counts as a DISLOCATION — the only regime where flash-loan arb pays.
    # Calm markets measure ~0.1%; stress events (cascades, depegs) blow past 0.5%.
    solana_dislocation_gross: float = 0.005
    solana_flash_fee: float = 0.0        # Balancer V2 / Morpho lend at 0%; Aave V3 would be 0.0005

    # --- Phase 0.5 Strategy Status Pre-Registration ---
    strategy_status_core_4h_long: str = "CANDIDATE"      # emission continues in paper tracking
    strategy_status_flash_short_burst: str = "SHADOW"    # log only, no emission
    strategy_status_core_shorts: str = "DISABLED"        # blocked
    strategy_status_flash_dip: str = "DISABLED"          # blocked
    strategy_status_forex_commodities: str = "DISABLED"  # non-crypto blocked

    # Triangular-arb detector (§6.2): Bellman-Ford negative-cycle over the currency graph.
    arb_triangular_enabled: bool = False  # Disabled per Phase 0.5 / Phase 4.4 protocol
    arb_tri_fee: float = 0.001          # taker fee per conversion (0.075% with BNB discount)
    arb_tri_buffer: float = 0.0005      # net must clear this to count as an opportunity

    # Cross-exchange inventory-arb detector (§6.3): Binance vs Bybit spot, simultaneous (no transfer).
    arb_cross_enabled: bool = False       # Disabled per Phase 0.5 / Phase 4.4 protocol
    arb_cross_fee_binance: float = 0.001
    arb_cross_fee_bybit: float = 0.001
    arb_cross_buffer: float = 0.0005


    @property
    def arb_symbols_list(self) -> list[str]:
        return [s.strip().upper() for s in self.arb_symbols.split(",") if s.strip()]


settings = Settings()
