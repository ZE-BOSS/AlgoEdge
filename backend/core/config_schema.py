"""
backend/core/config_schema.py

Global Root Configuration Schema
================================
Holds the combined UserConfig schema used by the database, live trading, and backtester.
Dynamically includes configuration blocks for all registered strategies.
"""

import uuid
from dataclasses import dataclass, field
from typing import Literal

from backend.strategies.strategy_orb.params import ORBParams
from backend.strategies.strategy_spike_resumption.params import SpikeResumptionParams
from backend.strategies.strategy_overnight.params import OvernightSessionParams
from backend.strategies.strategy_kronos.params import KronosStrategyParams
from backend.strategies.strategy_zero_loss.params import ZeroLossBoomCrashParams
from backend.strategies.strategy_roboquant.params import (
    RQNQPrecisionParams, RQNYORBParams, RQCrazyORBParams, RQTMeanReversionParams, RQCharlesMongerParams,
    RQFlashTriggerORBParams, RQScarfaceORBParams, RQIVBParams, RQGigaORBParams, RQSigmaBreakoutParams, QLIBSParams, QLDipBuyParams, QLGoldMacroParams, VIDZeroLossParams, RQDailyAnchoredVWAPParams, RQFridayRevisitParams, RQM30ORBParams, RQSRSweepParams,
)
from backend.strategies.strategy_av import params as _av
from backend.strategies.strategy_trend.params import TrendBreakoutParams
from backend.strategies.strategy_fib.params import FibTrendParams
from backend.strategies.strategy_vwap.params import VWAPParams

# AlphaVantiq research presets (strategies/strategy_av, 27 Nov 2026): config attribute -> params class
AV_SECTIONS = {
    "av_golden_engulf_flip": _av.AVGoldenEngulfFlipParams,
    "av_golden_twin_absorb": _av.AVGoldenTwinAbsorbParams,
    "av_nasdaq_rejection_flip": _av.AVNasdaqRejectionFlipParams,
    "av_sp_fresh_doji": _av.AVSPFreshDojiParams,
    "av_sp_twin_rejection": _av.AVSPTwinRejectionParams,
    "av_silver_absorb_flip": _av.AVSilverAbsorbFlipParams,
    "av_dow_big_trade_pin": _av.AVDowBigTradePinParams,
    "av_dow_absorption_zone": _av.AVDowAbsorptionZoneParams,
    "av_nasdaq_prev_day_doji": _av.AVNasdaqPrevDayDojiParams,
    "av_dow_doji_retest": _av.AVDowDojiRetestParams,
    "av_oil_trend_engulf": _av.AVOilTrendEngulfParams,
    "av_oil_retest_doji": _av.AVOilRetestDojiParams,
    "av_nikkei_trend_engulf": _av.AVNikkeiTrendEngulfParams,
    "av_dax_retest_rejection": _av.AVDAXRetestRejectionParams,
    "av_cable_liquidity_sweep": _av.AVCableLiquiditySweepParams,
}
# ─────────────────────────────────────────────────────────────────────────────
# RISK MANAGEMENT PARAMETERS
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class RiskParams:
    """
    Complete risk management configuration.
    Stored per-user in the database. Editable from the frontend Settings panel.
    Applied identically in live trading and backtesting.
    """
    # ── Core sizing ──────────────────────────────────────────────────────
    risk_per_trade_pct: float = 0.5
    """
    CHANGED 1.0 -> 0.5 (2026-08). RiskManagement_Spec §6.5 documents 1.0% with a
    0.25-3.0% user range, so 0.5 is well inside spec. Two reasons to sit at the low end
    as the OUT-OF-THE-BOX default:

    1. Interaction with the circuit breaker. max_concurrent_positions is 3. At 1.0% per
       trade, three simultaneous losers = 3.0% = EXACTLY max_daily_drawdown_pct, so the
       shipped configuration is one ordinary adverse hour away from halting itself for
       the day. At 0.5% the same cluster costs 1.5% and the breaker retains headroom for
       a second wave. A risk budget that can be exhausted by a single normal-variance
       sequence is not a budget.
    2. No demonstrated edge yet. Forensic review of 11 real USDCHF runs (1,272 trade
       groups) found every strategy negative under realistic costs, and APA's per-trade
       expectancy at -0.367R. Standard practice is 0.25-0.50% until an edge survives
       out-of-sample; raise this deliberately once it does, not before.
    """

    max_risk_hard_cap_pct: float = 2.0
    """
    Absolute position-sizer safety net - the hard ceiling on any single trade's risk.

    CHANGED 3.0 -> 2.0 (2026-08). At 3.0 a single trade could consume the entire
    max_daily_drawdown_pct (3.0%) budget, making the daily breaker unable to breach
    gradually - it would go from "fine" to "halted" on one fill. 2.0 also aligns with
    DriftJumpAlpha_Strategy_Spec_v2 §1's `max_risk_per_trade_pct: 2.0`, which is the
    only spec in the repo that states a per-trade ceiling explicitly.
    """

    min_rr: float = 3.0
    """
    Per RiskManagement_Spec §1.2/§6.5 (default 3.0). SEMANTIC NOTE: risk/engine.py:298
    compares this against the LAST active TP's RR (tp3_rr = 5.0), not against TP1, so at
    these defaults it never rejects anything. It is a ladder-shape sanity check, not a
    per-trade edge filter - do not read a passing signal as "RR >= 3 was verified".
    """

    sizing_method: Literal["fixed_pct", "kelly"] = "fixed_pct"
    """
    Stays fixed_pct. Kelly requires a stable, positive, well-estimated edge; the largest
    per-strategy sample in the forensic review was 43 trades on one symbol over 7 months.
    Kelly sizing on an edge estimated from 43 observations sizes the estimation error,
    not the edge.
    """

    kelly_fraction: float = 0.25
    kelly_lookback_trades: int = 100
    """
    CHANGED 50 -> 100. Matches DriftJumpAlpha_Strategy_Spec_v2 §1's
    `kelly_recalc_window_trades: 100`. A 50-trade window has a win-rate standard error of
    roughly +/-7pp, which propagates into a wildly unstable Kelly fraction.
    """

    multi_position_mode: bool = True
    sl_buffer_pips: float = 5.0  # DEPRECATED: now per-strategy (e.g. VWAPParams.sl_buffer_atr). Kept for DB compat.

    # ── Global stop / exposure floors (added 2026-08) ────────────────────
    # ENGINE WIRING REQUIRED for both: backend/risk/position_sizer.py has NO minimum-SL
    # guard and clamps only to the broker's volume_max (default fallback 100.0 lots).
    # That is how APA reached 40 lots on a $25,000 account - $4,000,000 notional, ~160x
    # account leverage, which MT5 rejects with retcode 10019 (No money). These two fields
    # are the portfolio-level backstop underneath the per-strategy min_sl_* floors.

    min_sl_pips: float = 10.0
    """
    Global minimum stop distance in pips, applied AFTER the strategy emits its signal and
    BEFORE sizing. 0 = disabled. Deliberately looser than the per-strategy floors
    (8-15 pips) so it acts as a last-resort backstop for strategies that have no floor of
    their own, not as the primary control. A signal whose stop cannot be widened to this
    without invalidating its own structure should be REJECTED, not silently re-priced.
    """

    max_account_leverage: float = 30.0
    """
    Hard ceiling on (total open notional / account equity). 0 = disabled.
    30:1 is the ESMA retail cap for FX majors and is the least arguable reference point
    available. This is the guard that would have caught the 160x case directly, and it
    catches it independently of whether the stop-distance bug is fixed - the two failure
    modes (tight stop -> huge lots) share a single observable symptom.

    [2.4] WIRED (2026-08-22): position_sizer.py::_margin_capped_lots now uses this
    value as the assumed leverage in its notional/leverage margin ESTIMATE
    (replacing the hardcoded FALLBACK_ACCOUNT_LEVERAGE=100.0) whenever MT5's own
    order_calc_margin is unavailable (backtests, terminal offline) — a lower
    leverage assumption makes the estimated required margin proportionally
    larger, which makes the margin-utilisation cap bind tighter, i.e. it
    functions as the leverage ceiling this field describes. 0 = defer to MT5's
    actual reported account leverage instead of this fixed figure. When MT5
    IS connected, order_calc_margin (the broker's real answer) is used
    directly and this field has no effect — enforcement then comes entirely
    from the broker's own margin requirements, which is the correct behaviour.
    """

    mt5_order_deviation_points: int = 20
    """
    [Task 1.9 / Part 11 §B6] Max allowed slippage for a live MT5 order, in MT5's own
    native `points` (the broker's `SYMBOL_POINT` — a raw price-granularity unit, NOT
    a pip or an "index point"; this is a different, MT5-idiomatic concept from the
    pip/point mismatches elsewhere in this file). 20 points is what mt5/order_manager.py
    hardcoded before this field existed — this makes it a real, user-editable setting
    rather than a constant, per your "stop deciding this for me" instruction. Left at
    20 (unchanged default) because whether that figure is too tight or too loose on any
    given instrument depends on your broker's actual reported SYMBOL_POINT for it, which
    this codebase cannot verify without a live MT5 connection — if you see orders
    rejected for "requote"/"off quotes" on a fast-moving symbol, raise this for that
    instrument (or globally) rather than assuming the default is wrong.
    """

    # ── Backtest fill realism ─────────────────────────────────────────────
    stop_fill_model: Literal["CONSERVATIVE", "EMPIRICAL", "OFF"] = "CONSERVATIVE"
    """
    How a BACKTEST fills a stop that a bar traded through.

    OFF          fill at the stop price. Only ever correct for reproducing an
                 old run bit-for-bit; on a jump market it is fiction.
    CONSERVATIVE (default) charge the measured MEAN overshoot for that symbol.
    EMPIRICAL    sample the measured overshoot distribution per trade.

    Measured from 365 days of ticks (backtester/fill_model.py): Crash 1000 mean
    0.403, Boom 1000 mean 0.353 of the distance to the bar extreme, against
    0.000 for a bar backtest. On the 2026 Crash/Boom book this setting alone is
    the difference between +1,065% and +361%. Live trading is unaffected -- real
    fills are whatever the broker gives.
    """

    stop_fill_seed: str = "algoedge"
    """Seed for EMPIRICAL sampling, so a run is reproducible."""

    # ── Margin / sizing-truth guards (Phase 2, [A1]-[A12]) ────────────────
    max_margin_utilisation_pct: float = 30.0
    """
    [2.1/A1] Ceiling on required margin as % of account equity for a single
    position. Was a hardcoded module constant in position_sizer.py — this is the
    real, user-editable field. Default kept at 30% per D-1 (2026-08-22 decision):
    this is not being lowered, only made visible and editable. Every trade this
    truncates now emits sizing_diagnostics.margin_truncation_pct and
    binding_constraint="margin" so the clamp is never silent.
    """
    min_deployable_risk_pct: float = 0.0
    """
    [2.2/A1] When the margin cap (above) would truncate a trade's realised risk
    below this floor, REJECT the trade (reason margin_ceiling_below_min_risk)
    instead of sizing a token position at some tiny fraction of the requested
    risk. 0.0 = disabled (take whatever the margin cap leaves). This is what
    stops a crypto symbol from silently trading at 0.05% risk forever instead
    of surfacing "this account cannot express 1% risk on this symbol".
    """
    min_stop_spread_multiple: float = 2.0
    """
    [2.11/A8] A stop must clear the round-trip spread by this multiple before it
    is tradeable (MIN_STOP_SPREAD_MULTIPLE, formerly a module constant in
    position_sizer.py). At 1.0x the trade is stopped out by the spread alone.
    """
    min_stop_cost_multiple: float = 0.0
    """
    [15.2] Reject a signal unless its stop is at least this many round trips
    wide: stop >= N x (spread + 2 x slippage). Read the multiple as "the broker
    takes at most 1/N of one R".

    This is an ECONOMIC floor, where min_stop_spread_multiple above is a
    PHYSICAL one. That one asks whether the broker will accept the stop; this
    one asks whether the stop can pay for the trade. They are easy to confuse
    and they are not the same question — 2x the spread, the current default of
    the other, hands the broker roughly half of every R.

    Measured on the Jan-Aug 2026 corpus (1,326 trade groups; see
    implementation/RESEARCH-2026-08-30-CORPUS.md §2): friction ran 0.056R to
    0.187R per round trip by strategy and up to 0.37R on individual pairings,
    and three strategies were profitable on price while losing money in cash.
    Applying this floor at 10x took the book from -$26,844 to -$3,504 keeping
    49% of trades; 15x reached +$415 keeping 27%; 20x over-filtered. So 10-15
    is the useful band.

    0.0 = disabled, and that is the default deliberately: switching it on
    rejects signals that are taken today, which is your call to make, not a
    default to change underneath you.
    """
    confluence_risk_tiers: list[tuple[int, float]] = field(
        default_factory=lambda: [(80, 100.0), (65, 75.0), (55, 50.0)]
    )
    """
    [2.10/A7] The confluence-scaled-risk ladder (score_floor, pct_of_base_risk),
    evaluated highest-floor-first — formerly hardcoded in
    position_sizer.py:get_confluence_scaled_risk. A score below every floor here
    deploys 0% (see reject_below_confluence).
    """
    reject_below_confluence: bool = True
    """
    [2.10/D-3] Per D-3 (2026-08-22 decision): outright REJECT signals scoring
    below every tier in confluence_risk_tiers (the default, matching existing
    behaviour) rather than clamping them to some minimum size. Set False to
    instead deploy at the lowest tier's fraction for any score above 0.
    """
    # ── [P5.1] Volatility-targeted sizing ────────────────────────────────────
    vol_target_annual_pct: float | None = None
    """Annualised volatility to size toward, e.g. 15.0 for 15%/yr. None (the
    default) disables it and every run reproduces fixed-fractional sizing exactly.

    Fixed-fractional risk keeps your DOLLAR risk constant while your VOLATILITY
    risk swings with the regime. This scales the fraction by
    `target_vol / realised_vol` so the risk you take matches the risk you meant
    to take — sizing up when calm, down when violent.

    research/24 §8 identified volatility clustering as the only measured, robust,
    uncompeted structure in the whole programme, and re-measurement on this
    repo's own bars put EURUSD D1 at ACF(r²) 0.117 / Ljung-Box 621 against Crash
    1000's 0.003 / 35. So it is worth real money on live instruments and
    approximately nothing on the synthetics. It is NOT an edge: a losing
    strategy sized better still loses. It reduces variance for a given mean.

    See backend/risk/vol_target.py."""

    vol_target_lookback_bars: int = 20
    """Bars of returns used to measure realised volatility. Short enough to react
    to a regime change, long enough that the estimate is not itself noise."""

    vol_target_min_scale: float = 0.5
    vol_target_max_scale: float = 2.0
    """Clamps on the scale factor, and they are load-bearing rather than
    decorative: `target/realised` diverges as realised volatility approaches
    zero, so an unusually quiet window would otherwise size at many multiples of
    the intended risk — immediately before the regime change that ended the
    quiet. These bound the damage in both directions."""

    min_lot_floor: bool = True
    """
    Never skip a trade because the account is too small for its size. When the
    risk % (or the hard cap) makes the lot, or a TP leg, smaller than the
    broker's minimum, that position / leg is opened AT the minimum lot instead,
    whatever the balance - every TP leg is kept. The trade can then risk more
    than risk_per_trade_pct (and more than max_risk_hard_cap_pct). Off: the old
    behaviour - refuse below the minimum ("below_broker_min_lot" /
    "account_too_small_for_sl_distance") and drop TP legs to fit the cap.
    """
    post_split_risk_tolerance_pct: float = 5.0
    """
    [2.12/A9] Replaces the hardcoded 1.05/1.10/1.01 post-split risk-cap
    tolerances in risk/engine.py. actual_risk_dollars is allowed to exceed
    requested_risk_dollars by this percentage before being rejected outright as
    post_split_risk_overshoot; a smaller residual overshoot up to this same
    tolerance is logged as a warning, not rejected.
    """
    exit_slippage_pips: float | None = None
    """
    [2.9/A6] Adverse slippage applied to SL/BE_SL/TRAIL_SL/SESSION_END/TIME_LIMIT
    exits only — never TP (a limit fill does not slip against you). None =
    default to slippage_pips (the entry-side cost value), so realised risk on a
    stop-out is not systematically understated relative to what was sized.
    """
    open_risk_weight: float = 0.5
    """
    [2.21/R9] How much of a still-open position's initial risk counts as
    "already lost" against the daily/weekly drawdown budget in the predictive
    scaling guard (risk/engine.py). 1.0 = old behaviour (100% of open risk
    counted as realised loss, which let 2-3 open positions exhaust a week's
    budget by Wednesday); 0.0 = ignore open risk entirely. 0.5 keeps the
    pre-emptive size-down while only hard-blocking at true budget exhaustion.
    """
    allow_pyramiding: bool = False
    """
    [2.17/D-2/P2-R2] Per D-2 (2026-08-22): max_positions_per_symbol default
    STAYS at 1. This is the opt-in override — when True, circuit_breaker.py's
    per-symbol check is skipped and max_positions_per_symbol governs stacking
    directly instead of acting as an on/off gate. False = today's behaviour.
    """
    min_bars_between_entries: int = 0
    """
    [2.17/P2-R2] Opt-in companion to allow_pyramiding: minimum bars between two
    entries on the same symbol even when pyramiding is allowed. 0 = disabled.
    """

    # ── Shared instrument cap: strategies + copy trading (4 Dec 2026) ───────
    max_symbol_open_risk_pct: float = 10.0
    """
    Cap on the total OPEN risk on one instrument, as % of balance, counting
    EVERYTHING on the account: the strategy bot's positions, the copy-trader's
    positions and pending orders, and manual trades (money to each stop). A new
    strategy trade or copied signal that would take the instrument past this is
    not placed. 25-27 Nov 2026: five or six gold sources lost on the same days
    (one ~20% day). 0 = off. Live only - backtests are unaffected.
    """

    # ── Portfolio governor (Phase 9 / Part 7 §7.4) ─────────────────────────
    max_cluster_risk_pct: float = 0.0
    """
    [9.5] Cap on aggregate OPEN risk (as % of balance) across every symbol in
    the same correlation cluster (e.g. XAUUSD+XAGUSD — see
    risk/portfolio_governor.py::SYMBOL_CLUSTERS). 0 = disabled (default —
    changes nothing until explicitly set). Prevents three strategies each
    independently sizing 1% risk on correlated symbols from silently
    stacking into 3% of correlated exposure.
    """
    max_net_direction_risk_pct: float = 0.0
    """
    [9.6] Cap on aggregate open risk (as % of balance) across every symbol in
    the same cluster taken in the SAME effective direction — e.g. XAUUSD
    long + XAGUSD long + EURUSD long is treated as one USD-short bet, not
    three independent ones (USDJPY/USDCHF/USDCAD's direction is inverted for
    this purpose — a USDJPY BUY is a long-USD bet, netting against an
    EURUSD SELL, not an EURUSD BUY). 0 = disabled (default).
    """
    symbol_cluster_overrides: dict[str, str] = field(default_factory=dict)
    """[9.5/9.6] Per-user overrides/additions to the default SYMBOL_CLUSTERS table. Empty = use the built-in defaults unchanged."""

    strategy_risk_budget_pct: dict[str, float] = field(default_factory=dict)
    """
    [9.7] Per-strategy share of `max_daily_drawdown_pct`/`max_weekly_drawdown_pct`,
    as a percentage OF THAT BUDGET (e.g. `{"VWAP_v1": 40.0}` means VWAP's realised
    losses today may not exceed 40% of the day's drawdown budget, leaving the rest
    for every other strategy). A strategy not listed is unrestricted (today's
    behaviour — empty dict changes nothing). This is the fix Part 7 §7.4 describes:
    "a high-frequency engine (VWAP) cannot consume the daily/weekly DD budget a
    low-frequency one (APA) needs." Scoped to REALISED P&L only — open
    (unrealised) risk remains globally shared across strategies, since
    attributing floating P&L per-strategy at guard-check time would need
    plumbing this codebase doesn't have yet (CircuitBreaker.get_open_risk() is
    account-wide, not per-strategy).
    """

    # ── Backtest <-> live parity (Phase 4) ─────────────────────────────────
    sizing_basis: Literal["STATIC", "BALANCE", "EQUITY"] = "STATIC"
    # [2026-09-21] The capital STATIC sizes against, when you want to state it
    # rather than inherit it. A backtest otherwise anchors to the balance typed
    # on the run; live anchors to prop_firm.initial_balance (prop) or to the
    # first balance the process observes (personal) — which moved on every
    # restart. Set it and both paths use this figure; leave it None for the
    # old behaviour.
    sizing_static_balance: float | None = None
    """
    [4.2/D1] What position sizing is computed against. `STATIC` (default) sizes
    every trade against `PropFirmParams.initial_balance`, never the live/running
    balance — this is the existing backtest behaviour (which always uses the
    run's fixed `initial_balance`) and matches the explicit prior decision
    recorded in risk/engine.py's evaluate_signal ("We have completely removed
    compounding per user request"). `BALANCE` sizes against the live closed
    balance (compounds as realised P&L accumulates). `EQUITY` sizes against
    live floating equity (balance + open P&L).

    BEFORE this field existed, live PERSONAL accounts silently used `BALANCE`
    (bot_service.py passed the live `account_balance` as `initial_balance` for
    any non-prop-firm account) while backtests and prop-firm accounts always
    used `STATIC` — a real backtest/live divergence for the majority
    (personal-account) case. Defaulting this to `STATIC` closes that gap by
    making personal-live match backtest, not by changing backtest. Set to
    `BALANCE`/`EQUITY` explicitly if you want live personal accounts to
    compound size with account growth.
    """

    be_spread_multiple: float = 2.0
    """
    [4.5/D6/F4] Live's break-even buffer used a hardcoded `2.0x` spread safety
    margin (`position_manager.py`); the backtest path
    (`backtester/engine.py::_breakeven_stop`) used spread directly (1x) as one
    of the `max(spread, atr_buffer, pip_buffer)` candidates — a real
    backtest/live divergence. Both now call the same
    `breakeven_manager.resolve_be_buffer()` with this shared multiplier.
    Default kept at `2.0` (live's prior, more conservative value) rather than
    backtest's looser `1.0x`: when forced to converge two diverging defaults,
    this codebase's standing policy is to pick the safer one, not silently
    thin an existing margin — see `min_sl_pips`'s docstring for the
    inverse case (where the safer choice was the OPPOSITE direction, because
    there the field was a rejection gate, not a buffer size). Net effect:
    backtest's BE buffer is now very slightly wider by default than before.
    Set to `1.0` to restore backtest's old, narrower spread term.
    """

    slot_brake_r: float = 0.0
    """
    A slot's drawdown brake, in R. 0 (shipped) = off.

    When set, a slot's position size falls linearly with THAT SLOT's own realised
    drawdown, down to `slot_brake_floor` of normal once it is `slot_brake_r` R
    below its own peak. Nothing here reads any other slot: the brake lives on the
    slot's own circuit breaker (risk/slot_book.py).

    Measured 2026-09-19 on eight real slot streams
    (implementation/PER-SLOT-RISK-DESIGN-2026-09-19.md §6): at 30R it cut a broken
    slot's damage by about 60% and roughly halved the book's drawdown, and cost
    about 30% of the return when every slot was healthy. It is off by default
    because arming it changes what every existing slot earns; set it per slot in
    Settings -> Strategy -> Risk, or here to give new slots a starting value.
    """

    slot_brake_floor: float = 0.25
    """The smallest fraction of normal size the brake may scale a slot down to."""

    use_strategy_exit_defaults: bool = True
    """
    Whose exits a LIVE trade runs under. True: each strategy's measured exits
    (strategies/strategy_defaults.py) replace any exit setting here that is still
    at its shipped default — which, for ORB, VWAP and DriftJumpAlpha, means
    break-even and trailing OFF, and for the synthetic strategies break-even OFF.
    False: the break-even, trailing and target values on Settings -> Risk apply
    to every strategy exactly as entered.

    The Backtester has had this switch (`use_strategy_exit_defaults` on its
    request) for a while; live had none. So a user who set break-even and
    trailing "Either at 1R" saw neither happen on those strategies, because
    "Either" is the default value and was therefore indistinguishable from
    "not set" (2026-09-18). Default stays True: the measured exits are what the
    research found better, and changing live behaviour is the user's call.
    """

    trail_require_be_first: bool = False
    """
    [4.6/D7/F3] Whether trailing may only begin after break-even has been
    applied. Backtest (`risk/engine.py::manage_open_position`) previously
    ALWAYS required BE first (hardcoded `if trail_method and be_applied`);
    live (`position_manager.py`) NEVER did (trailing ran independently of
    `be_applied`). Both now honour this single flag. Default `False` matches
    live's prior behaviour and is also required by Part 4's stated use case
    (trailing at 1R without waiting for break-even) — flip to `True` to
    restore backtest's old (stricter) behaviour.
    """

    # ── TP structure ─────────────────────────────────────────────────────
    tp_levels: int = 5
    tp_count: int = 3
    tp_splits: list[float] = field(default_factory=lambda: [50.0, 30.0, 20.0])
    """
    CHANGED [40,35,25] -> [50,30,20] (2026-08). RiskManagement_Spec is internally
    inconsistent here: §2.3 documents 30/25/20/15/10 across five tiers while §6.5
    documents [40,35,25] across three. Either way the change is a front-load.

    Reasoning: costs are a FIXED subtraction from every trade's R, so they are
    proportionally most damaging on the nearest target and least damaging on the runner -
    but the nearest target is also the only one with a hit rate high enough to be
    estimated from realistic sample sizes. Weighting 50% into TP1 reduces the strategy's
    dependence on a 5R tail that the forensic data shows is rarely reached, and cuts
    per-trade P&L variance. The user's own runs used 20/40/40, which does the opposite:
    it puts 80% of size on the two targets with the weakest evidence behind them.
    """

    tp1_rr: float = 1.5
    """
    CHANGED 1.0 -> 1.5 (2026-08). This is the single most consequential risk default.

    On an FX major, round-trip friction is ~3.0 pips (2.0 spread + 0.4 slippage + ~0.6
    commission at $6/lot). Against the 12-pip stops this configuration now produces, that
    is ~0.25R of dead cost on EVERY trade, win or lose.
        TP1 @ 1.0R -> win nets 0.75R, loss costs 1.25R -> break-even hit rate 62.5%
        TP1 @ 1.5R -> win nets 1.25R, loss costs 1.25R -> break-even hit rate 50.0%
    1.0R is not a target, it is a demand for a 62.5% hit rate before the strategy earns
    anything - and every self-reported win rate behind these strategy docs (64-75%) is an
    unverified marketing claim measured without costs. 1.5R restores a symmetric,
    honestly-statable requirement.

    DOC CONFLICT: RiskManagement_Spec §6.5 documents tp1_rr = 3.0 / tp2 5.0 / tp3 7.0.
    That grid is unusable for these strategies - a 3R first target on a 12-pip stop is 36
    pips, inside a 90-minute session window, on a pair whose whole daily range is ~55
    pips. The strategy docs' 1R/3R/5R grid is the operative one; 1.5/3/5 is that grid
    corrected for costs. RiskManagement_Spec.md §6.5 has been annotated accordingly.
    """

    tp2_rr: float = 3.0
    tp3_rr: float = 5.0
    tp4_rr: float = 10.0
    tp5_rr: float = 15.0

    tp_volume_pcts: list[float] | None = None
    """
    [5.1/5.2/Part4] Explicit per-TP volume allocation, replacing the
    string-ish `tp_splits`. `None` (default) keeps `tp_splits` as the active
    source — this is a deprecated ALIAS, not a removal: `MultiTPManager`
    normalises whichever one is set to the active `tp_count`, and forces
    `[100]` whenever `tp_count == 1` regardless of either field's contents
    (a single TP has nothing to split). Set this explicitly to stop using
    `tp_splits`.
    """

    # ── Break-even ───────────────────────────────────────────────────────
    be_trigger_rr: float = 2.0
    """
    CHANGED 1.5 -> 2.0 (2026-08-23), so break-even sits STRICTLY ABOVE tp1_rr.

    History: this was 1.0, then moved to 1.5 to "coincide exactly with tp1_rr" on
    the reasoning that BE should arm the moment 50% of the position is booked.
    That reasoning was right about the ordering and wrong about how to achieve it,
    because coinciding is not ordering — it is a race.

    Measured on XAUUSD/APA, 2026-06-01 to 2026-08-23 (7 signals, 21 legs):

        SL         17 legs   81%   -483.78
        TRAIL_SL    4 legs   19%    +12.34
        TP           0 legs    0%

    Zero take-profits across the whole run. With `be_trigger_rr == tp1_rr`, the
    bar that first touches 1.5R arms break-even, and TP1's limit only fills on a
    later bar — so any retracement inside the move scratches the leg at entry
    before the partial it was supposed to protect ever pays. BE was consistently
    winning the race against the event it exists to follow.

    2.0 restores the intended ordering under every `be_mode`: TP1 fills at 1.5R,
    BE cannot arm on RR until 2.0R, and under TP_HIT/EITHER the TP1 fill itself
    arms it first anyway. See `be_mode` below, which is the primary fix.
    """

    be_buffer_pips: float = 0.0
    """
    CHANGED 2.0 -> 0.0 (2026-08). A FIXED pip buffer is scale-blind, and at these stop
    distances it is actively dangerous.

    The user's runs used be_buffer_pips = 10 against APA stops with a 3.47-pip median.
    On BE the SL is set to entry + 10 pips = entry + ~2.9R - which is ABOVE the market at
    the moment BE fires (price is at ~1R). backtester/engine.py:434 sees an SL on the
    wrong side of the open, classifies it as a gap, and fills it. Net effect: every
    surviving sub-position is force-closed at a profit the strategy never earned, the
    bar after TP1. That is a mechanical profit generator, and it is a strong candidate
    for the artifact behind "winners sized 1.63x larger than losers" and a positive
    dollar P&L on a -0.367R expectancy.

    0.0 means BE moves the stop to exactly entry. Spread cover is supplied by
    be_buffer_atr_mult and by BreakevenManager's live-spread term - both scale-aware.

    ENGINE BUG: backtester/engine.py:478 and portfolio_engine.py:400 (the TP1-hit
    sibling-BE path) read ONLY be_buffer_pips - they ignore be_buffer_atr_mult and the
    live spread that BreakevenManager correctly uses via max(spread, atr, pips). With
    this default they now behave correctly by accident; they should be fixed to use the
    same max() so a user re-raising be_buffer_pips cannot resurrect the artifact.
    """

    be_offset_pips: float = 0.0  # legacy alias kept for db compat - tracks be_buffer_pips

    be_buffer_atr_mult: float = 0.10
    """
    CHANGED 0.0 -> 0.10 (2026-08). The scale-aware replacement for be_buffer_pips.
    BreakevenManager applies buffer = max(live_spread, atr_mult x ATR, pips x pip_size),
    so this guarantees the break-even stop clears at least a fraction of current
    volatility no matter the instrument. 0.10 x ATR is ~0.7 pips on USDCHF M15 and ~1.5
    NQ points - enough to cover the spread without ever landing above the market.
    """

    be_mode: Literal["RR", "TP_HIT", "EITHER", "NONE"] = "EITHER"
    """
    [5.1/5.3/Part4] `RR` ignores `tp1_hit` and fires purely off `be_trigger_rr`.
    `TP_HIT` fires only when `be_trigger_tp_level` actually CLOSES. `EITHER`
    fires on whichever comes first. `NONE` disables BE entirely.

    STAYS "EITHER" (2026-08-23), with the real fix applied to the THRESHOLD
    instead — see `be_trigger_rr` above.

    The zero-take-profit result was never caused by this mode. It was caused by
    `be_trigger_rr == tp1_rr`: two conditions on the same price, one a level
    TOUCH and one a limit FILL. The touch is true on the bar that reaches the
    price; the fill needs the next bar. So the touch always won, and the partial
    it was meant to follow never paid.

    Separating the thresholds (BE at 2.0R, TP1 at 1.5R) removes the race without
    removing a trigger — which matters, because `TP_HIT` alone has a real hole:
    if TP1 never fills (single-TP setups, a structural target the grid overrode,
    a gap straight through), break-even would never arm AT ALL and the position
    would ride to its original stop. `EITHER` keeps the R-multiple as a backstop
    for exactly that case.

    So the ladder is: TP1 fills at 1.5R and arms BE; if it somehow does not, the
    2.0R touch arms it anyway. Both triggers live, neither able to pre-empt the
    take-profit.
    """
    be_trigger_tp_level: int = 1
    """[5.1/5.3] Which TP level's close counts as the BE trigger under `TP_HIT`/`EITHER` modes. Default 1 = today's `be_on_tp1_hit` behaviour."""

    # ── Circuit breakers — portfolio-level (always active) ───────────────
    # All four retained at RiskManagement_Spec §6.5 values. They were not the problem:
    # the forensic failures came from stop sizing upstream, and a drawdown breaker cannot
    # protect an account from a strategy whose stops sit inside the spread — it can only
    # decide how fast the loss is booked. Verified against spec rather than re-tuned.
    max_daily_drawdown_pct: float = 3.0    # spec §6.3/§6.5 default 3.0 (range 1-10)
    max_weekly_drawdown_pct: float = 6.0   # spec §6.3/§6.5 default 6.0 (range 3-20)
    max_daily_trades: int = 5  # DEPRECATED: now per-strategy (VWAPParams.max_trades_per_day, etc.). Kept as fallback.
    max_concurrent_positions: int = 3
    """
    Spec §6.5 default 3 (range 1-10). Retained — but note it only became defensible
    once risk_per_trade_pct dropped to 0.5: 3 x 0.5% = 1.5% aggregate at risk against a
    3.0% daily breaker. At the old 1.0% it was 3.0%, i.e. no headroom at all.
    """
    max_positions_per_symbol: int = 1

    max_daily_trades_by_strategy: dict[str, int] = field(default_factory=dict)
    """
    [2.18/P2-R3] Per-strategy override of max_daily_trades, keyed by strategy_id
    (e.g. {"VWAP_v1": 8}). A strategy not listed here falls back to the global
    max_daily_trades. Empty dict = today's global-only behaviour.
    """
    max_concurrent_positions_by_strategy: dict[str, int] = field(default_factory=dict)
    """
    [2.19/P2-R4] Per-strategy override of max_concurrent_positions, keyed by
    strategy_id. A high-frequency engine (e.g. VWAP) can be given a smaller
    concurrent-position budget than a low-frequency one (e.g. APA) without
    lowering the global cap for everyone. Empty dict = global-only behaviour.
    """

    # Target profit halts
    target_profit_enabled: bool = False
    """Master switch for this slot's profit targets. Off means no target of any
    scope is armed, whatever the amounts below say."""

    profit_target_scopes: list[Literal["TRADE", "DAY", "WEEK", "MONTH"]] = field(
        default_factory=lambda: ["DAY"])
    """Which profit targets are armed, any combination of "TRADE", "DAY",
    "WEEK" and "MONTH". More than one can run at once: a $50 per-trade target
    and a $200 weekly target coexist, and whichever is reached first acts.

    A target is always resolved PER SLOT (symbol x strategy) because a slot owns
    its own circuit breaker, so it counts this slot's trades and nothing else's.
    That is the whole point: a Boom slot $20 in profit against a $50 target must
    not be closed because a Crash slot is $40 up at the same moment."""

    profit_target_basis: Literal["BALANCE", "FLOATING"] = "BALANCE"
    """What the target measures.

    "BALANCE" counts REALISED profit only — trades this slot has already closed
    in the period. A position still open contributes nothing until it closes.

    "FLOATING" counts realised profit PLUS the unrealised profit of this slot's
    open positions, which is what lets a target fire while a trade is running.
    It reads only this slot's own positions, never account equity: account
    equity is the sum of every slot's floating P&L, so using it would close one
    symbol's trade because a different symbol was up."""

    profit_target_action: Literal["CLOSE", "PAUSE", "CLOSE_AND_PAUSE"] = "CLOSE"
    """What happens when a target is reached.

    "CLOSE" banks it and carries on: this slot's open positions are closed and
    the slot stays free to take the next signal. This is the default and is what
    a profit target means to most people — on a daily target it takes the money
    off the table without ending the day.

    "PAUSE" stops this slot taking NEW entries for the rest of the period and
    leaves open positions alone — the behaviour every version before 2026-09-27
    had, and the only one it had.

    "CLOSE_AND_PAUSE" does both: flattens, then stops the slot for the rest of
    the period.

    "TRADE" scope always closes and never pauses, whatever this says: a per-trade
    target that did not close the trade would mean nothing, and one that paused
    the slot would end the day on the first winner."""

    accounting_utc_offset_hours: float = 0.0
    """The hour offset from UTC at which this account's DAY, WEEK and MONTH roll
    over, for every daily/weekly/monthly limit and profit target.

    0.0 (UTC) is the default: the boundary the bot has always used, restored on
    2026-09-29 after a brief change to West Africa Time. It is a bot setting
    only; what the dashboards SHOW is not affected by it. Set 1.0 to roll this
    account's limits at midnight WAT instead.

    This moves the BOUNDARY only. Timestamps are still stored in UTC."""

    profit_target_is_pct: bool = False
    """Read the amounts below as a PERCENT of the period's starting balance
    rather than as money. The period start is the day/week/month start balance,
    or for "TRADE" scope the account balance when that trade opened."""

    max_trade_profit: float = 50.0
    """"TRADE" scope target: close a single signal group once it is this far in
    profit. Measured on that group alone, so two open groups each need to reach
    it on their own.

    This is deliberately NOT the same thing as `tp1_rr`. A take-profit is a
    resting order at a price fixed when the trade opened; this is a running
    check on money, it can be changed mid-trade, and it fires on the bar the
    threshold is crossed rather than needing the price to trade there."""

    max_daily_profit: float = 500.0
    """"DAY" scope target, on this slot's profit since the day rolled over."""

    max_weekly_profit: float = 2000.0
    """"WEEK" scope target, on this slot's profit since the week rolled over."""

    max_monthly_profit: float = 8000.0
    """"MONTH" scope target, on this slot's profit since the month rolled over."""

    # Trailing stops
    trail_method_tp1: str = "NONE"
    """
    [5.1/5.2/F2] Did not exist before — `MultiTPManager.trail_methods[0]` was
    hardcoded `None`, so with `tp_count=1` trailing was structurally
    impossible no matter what was configured. `"NONE"` (default) preserves
    that prior behaviour exactly; set to `ATR_TRAIL`/`STRUCTURE_TRAIL`/
    `FIXED_PIPS`/`PCT_TRAIL` to enable trailing on a single-TP position.
    """
    trail_method_tp2: str = "ATR_TRAIL"
    trail_method_tp3: str = "STRUCTURE_TRAIL"
    trail_method_tp4: str = "ATR_TRAIL"
    trail_method_tp5: str = "STRUCTURE_TRAIL"
    atr_trail_multiplier: float = 1.5
    atr_trail_multiplier_tp1: float = 1.5
    atr_trail_multiplier_tp2: float = 1.5
    atr_trail_multiplier_tp3: float = 1.5
    atr_trail_multiplier_tp4: float = 1.5
    atr_trail_multiplier_tp5: float = 1.5
    trail_pips: float = 15.0
    trail_pct: float = 0.5
    trail_activation_rr: float = 2.0
    """
    CHANGED 1.5 -> 2.0 (2026-08-23), for the same reason as `be_trigger_rr`.

    The previous note here already identified the failure exactly — *"the trail
    could scratch the position out before the partial it was supposed to protect
    had been taken"* — and then set this value EQUAL to `tp1_rr`, which does not
    fix that. Equal is not "after": both conditions become true on the same bar,
    and a level-touch beats a limit-fill because the fill needs a subsequent bar.

    That is visible in the measured run: of 21 legs, 4 exited `TRAIL_SL` and 0
    exited at a take-profit. The trail was activating at the exact price TP1 was
    waiting at, then trailing the leg out of the move.

    2.0, plus `trail_mode = "TP_HIT"` below, puts the de-risking ladder in the
    only order that makes sense: TP1 fills -> break-even arms -> trail activates.
    """

    trail_mode: Literal["RR", "TP_HIT", "EITHER", "NONE"] = "EITHER"
    """
    [5.1/5.4/Part4] Same semantics as `be_mode`, for trailing's activation.
    `RR` activates once `unrealized_r >= trail_activation_rr`, independent of
    any TP fill. `TP_HIT` activates only once `trail_trigger_tp_level` has
    actually CLOSED. `EITHER` accepts both.

    CHANGED "RR" -> "EITHER" (2026-08-23), matching `be_mode`.

    Under the old `RR` + `trail_activation_rr == tp1_rr` pairing, the trail armed
    on a price touch at exactly the level TP1 was waiting at and trailed the
    position out before the partial filled — 4 of 21 legs in the measured run
    exited `TRAIL_SL` with 0 take-profits anywhere. The fix is the separated
    threshold (2.0R, above TP1's 1.5R), not the removal of the R-multiple
    trigger: `EITHER` keeps trailing reachable on a runner that blows through
    the grid without a clean fill.

    `trail_trigger_rr` below is the user-facing name for the threshold;
    `trail_activation_rr` is the value actually read, for backward compatibility
    (both must agree — see 5.4/5.5's engine wiring).
    """
    trail_trigger_rr: float = 2.0
    """[5.1/5.4] User-facing alias for `trail_activation_rr` under the new exit-ladder naming. Keep the two in sync — see `trail_mode`. CHANGED 1.5 -> 2.0 alongside it."""
    trail_trigger_tp_level: int = 1
    """[5.1/5.4] Which TP level's close activates trailing under `TP_HIT`/`EITHER` `trail_mode`."""

    trail_step_pips: float = 5.0
    trail_structure_bars: int = 3
    trailing_stop_activation_rr: float = 2.0  # legacy alias
    trailing_step_pips: float = 5.0           # legacy alias

    # DEPRECATED: moved to PropFirmParams.max_daily_loss_pct. Kept for db compat.
    max_daily_loss_pct: float = 5.0


# ─────────────────────────────────────────────────────────────────────────────
# SYNTHETIC-INDEX STRATEGIES (Boom mirror + the three template strategies)
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class SynthParams:
    """Shared parameters for SpikeFade_v1, RangeRevert_v1, RangeBreakout_v1 and TrendDrift_v1.

    One dataclass covers all three because they share an entry/exit skeleton and
    differ only in the entry predicate — see strategy_synth/engine.py.

    Stops are wide by default. On jump instruments the stop is what the spike gaps
    through, and research/24 §4.1 measured ~1 R of unmodelled slippage at
    0.5 x ATR against ~0.2 R at 5 x ATR, so a tight stop here converts a spike into
    a multi-R loss. Per-symbol overrides: strategy_defaults.py::SYNTH_SLOT_PARAMS.
    """
    stop_atr_multiple: float = 5.0
    tp1_rr: float = 1.5
    spike_k_atr: float = 3.0
    revert_k_atr: float = 2.0
    breakout_lookback: int = 20
    ema_fast: int = 20
    ema_slow: int = 50
    require_adx: bool = True
    min_adx_to_trade: int = 20
    max_trades_per_day: int = 6
    max_daily_risk_pct: float = 4.0

    # ── Optional confluences (2026-09-14 study) ──────────────────────────────
    # Each is OFF by default, so a saved config behaves exactly as before. They
    # are the flags backend/analytics/synth_research.py records on every
    # candidate, evaluated on the signal bar with the same arithmetic, so a
    # combination measured there reproduces here. All are checked BEFORE the
    # daily budget is charged: a filtered signal costs no budget.
    side: str = "both"
    """"both", "long" or "short"."""
    require_trend_with: bool = False
    """EMA fast/slow regime must point the trade's way."""
    require_htf_trend: bool = False
    """Close on the trade's side of a 600-bar M5 EMA that also slopes that way
    over 12 bars (ORB_v1's trend confluence). Widens the M5 window to 3000."""
    adx_filter: str = "OFF"
    """"OFF", "TREND" (ADX(14) >= 20) or "RANGE" (ADX(14) < 20)."""
    require_vol_high: bool = False
    """ATR(14) at or above its median of the last 288 bars (one day)."""
    require_candle_confirm: bool = False
    """The signal bar closed in the trade's direction."""
    require_strong_close: bool = False
    """The signal bar closed in its outer 30% on the trade's side."""
    time_filter: str = "ALL"
    """"ALL", "LONDON" (07:00-16:00 UTC) or "NEWYORK" (12:30-21:00 UTC), on the signal bar."""
    max_hold_bars: int = 0
    """Close a position still open this many M5 bars after entry, at that bar's
    close. 0 = off. The 2026-09-14 study measured every result with 288 (one day)."""


@dataclass
class BoomDriftJumpParams:
    """Tunable parameters for BoomDriftJump_v1 — the Boom mirror of DriftJumpAlpha.

    Defaults mirror DriftJumpAlphaParams, because the strategy is the same logic
    reflected. Source: research/25.
    """
    drift_ema_fast: int = 20
    drift_ema_slow: int = 50
    min_adx_to_trade: int = 20
    jump_entry_percentile_threshold: float = 95.0
    trade_jumps_enabled: bool = False
    min_rrr_to_accept_trade: float = 1.5
    max_trades_per_day: int = 6
    max_daily_risk_pct: float = 4.0
    adx_gate_mode: str = "REDUCED_SIZE"
    adx_gate_min_size_modifier: float = 0.1
    tp1_rr: float = 5.0


# ─────────────────────────────────────────────────────────────────────────────
# STRATEGY TWO (CRASHBOOM) PARAMETERS
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class DriftJumpAlphaParams:
    """
    Tunable parameters for the Drift & Jump Alpha engine.
    Source: docs/DriftJumpAlpha_Strategy_Spec_v2.md

    AUDITED 2026-08 — NO DEFAULTS CHANGED. Every field below already matches the spec
    exactly, and DriftJumpAlpha is the only strategy in the book that shipped with an
    explicit exposure ceiling. It is also structurally exempt from the FX cost-floor
    problem that drove the rest of this audit: it trades Deriv synthetics, where §8
    measures round-trip spread at ~1,430 points on Crash 1000, and its stop is an
    ATR/structure stop (§7: `atr_multiple: 1.5`, `buffer_atr_multiple: 0.2`) rather than
    a wick-flush structural stop, so it cannot degenerate to a sub-spread distance.

    Spec §1 fields NOT yet exposed here (each is currently hard-coded or absent in
    strategy_two/engine.py — enumerated for the backlog, deliberately NOT added as
    parameters, because adding a config field the engine never reads is exactly the
    dead-parameter failure this audit found in strategies four and five):
      min_ema_separation_atr_multiple (0.2), adx_period (14),
      pullback_max_distance_atr_multiple (1.0), swing_lookback_bars (5),
      exit atr_multiple (2.0) + adaptive low/high vol variants (1.5/2.5),
      min_hold_bars_before_trailing (3), stop_loss buffer_atr_multiple (0.2),
      widen_multiple_at_hard_threshold (1.5), flatten_all_at_percentile,
      max_concurrent_positions (1), max_weekly_drawdown_pct (8.0).
    """
    drift_ema_fast: int = 20       # spec §1 fast_ema_period
    drift_ema_slow: int = 50       # spec §1 slow_ema_period
    min_adx_to_trade: int = 20     # spec §1 secondary_trend_strength_filter.min_adx_to_trade
    jump_entry_percentile_threshold: float = 95.0  # spec §1/§6

    trade_jumps_enabled: bool = False
    """
    Spec §6: Setup B is "experimental, opt-in, hard-gated" and §9 found no evidence for
    the timing edge it assumes on Crash 1000. Correctly False. Do not flip this to True
    as a convenience default — §1 states the gate must not "become a simple default-off
    flag", and §6 notes Setup B's deliberately tighter stop mechanically produces LARGER
    lots for the same risk %, which is the same arithmetic that produced the 40-lot APA
    positions elsewhere in this book.
    """

    control_test_passed: bool = False  # spec §8 gate — must stay False until a real pass is on record

    aggregate_max_lots_per_symbol: float = 6.0
    """
    Spec §1 challenge_account_lot_ceiling: 6.0, "matches the $25k Crash 1000 BloomFunded
    tier used in current backtests", enforced as "a hard clamp applied AFTER the risk-%
    sizing formula, before order submission — never a soft warning".

    This is the correct pattern and it is why the new RiskParams.max_account_leverage was
    added: the 160x-leverage APA case would have been caught by an equivalent ceiling.
    Re-check this value whenever account size or challenge provider changes — it is a
    broker rule, not a tuning knob, and §1 says it must "never be inferred".
    """

    # ── Previously dead config (referenced via getattr(..., 0) in engine.py but
    # never defined here, so UI-submitted values were silently dropped by the
    # backtest route's hasattr() filter before ever reaching the dataclass) ──
    spike_threshold_pips: float = 0.0
    """
    Jump-detection threshold in pips (via get_pip_size()). 0 = disabled, falls back
    to the engine's ATR-based jump threshold (4x ATR) instead.
    """
    recovery_target_pips: float = 0.0
    """
    Minimum post-drift recovery distance (in pips) folded into Setup A's take-profit
    floor. 0 = disabled, TP floor uses only the ATR/RR-based targets.
    """

    # ── Spec §1 risk guardrails (previously unimplemented as trading gates —
    # the generic circuit breaker enforces portfolio-level caps, but not these
    # strategy-specific values). Defaults per spec §1's risk_management block. ──
    max_trades_per_day: int = 6
    max_daily_risk_pct: float = 4.0
    max_consecutive_losses: int = 4
    cooldown_after_max_losses_hours: int = 12
    min_rrr_to_accept_trade: float = 1.5

    max_losses_per_day: int = 0
    """
    [12.2/Part14] Generic daily loss guardrail, standardised across every
    strategy (was only on VWAPParams). Distinct from `max_consecutive_losses`
    (which triggers a time-based cooldown regardless of how the day's other
    trades went) — this is a flat daily count, same semantic as VWAP's
    `max_losses_per_day`. 0 = disabled (this strategy's existing
    `max_consecutive_losses`/cooldown mechanism remains the operative guard
    by default).
    """

    adx_gate_mode: Literal["BLOCK", "REDUCED_SIZE"] = "REDUCED_SIZE"
    """
    [6.13/S18] What to do when ADX falls below `min_adx_to_trade`. CHANGED
    from a hard BLOCK (the entire Drift Regime was declared inactive and the
    setup discarded). `REDUCED_SIZE` (default) instead scales `size_modifier`
    by the current ADX's percentile rank within its own recent (100-bar)
    history — a weak-but-not-bottom-decile trend still trades, just smaller,
    rather than being treated identically to a dead-flat market. `BLOCK`
    restores the old behaviour exactly.
    """
    adx_gate_min_size_modifier: float = 0.1
    """[6.13/S18] Floor on the ADX-percentile size multiplier under REDUCED_SIZE mode — never scales a sub-threshold-ADX trade down to zero size, only to this minimum fraction."""

    tp1_rr_override: float | None = 0.5
    """
    [2.15] Replaces the strategy_id == "DriftJumpAlpha" branch that used to be
    hardcoded into risk/multi_tp.py::calculate_tp_levels. Kept at 0.5 (the
    prior hardcoded value) by default — crash-spike setups reverse fast, so a
    much tighter TP1 than the global RiskParams.tp1_rr is intentional. None =
    use the global tp1_rr like every other strategy. Threaded into
    MultiTPManager via risk_config["tp1_rr_overrides_by_strategy"], built by
    the caller (backtest.py routes / bot_service.py) — MultiTPManager is a
    single shared instance across every strategy in a portfolio run, so this
    cannot be a flat global override.
    """


# ─────────────────────────────────────────────────────────────────────────────
# INSTRUMENT PROFILE SETTINGS (per-user overrides)
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class InstrumentSettings:
    """
    DEPRECATED [12.1/12.3/Part14] — superseded by `InstrumentSlot` /
    `UserConfigV2.instrument_slots`. Kept (not removed) so an old saved
    config JSON still round-trips: `UserConfigV2.from_dict` auto-migrates any
    `instrument_settings` list into one `InstrumentSlot` per entry (12.4)
    whenever the incoming data has no `instrument_slots` of its own. Do not
    add new fields here — add them to `InstrumentSlot` instead.

    Per-user instrument-level settings that override the global instrument profile.
    Stored in UserConfigV2. Allows users to customize behaviour per symbol.
    """
    symbol:          str
    strategy_id:     str   = "VWAP_v1"      # The registry ID of the strategy to run
    enabled:         bool  = True           # Trade this symbol at all
    max_lot_override: float | None = None # Cap lot size (safety)
    custom_sl_buffer: float | None = None # Override profile's sl_buffer_pips
    notes:           str  = ""              # User label (e.g. "V75 main account")


@dataclass
class InstrumentSlot:
    """
    [12.1/Part14] One symbol+strategy pairing, with optional per-slot risk
    overrides. Replaces `InstrumentSettings`' "one strategy per symbol" model:
    the SAME symbol may now appear in more than one slot under different
    `strategy_id` values (e.g. USDCHF running VWAP_v1 and ORB_v1
    concurrently) — something a symbol-keyed structure could never express.

    `slot_id` is a real UUID, deliberately NOT derived from `symbol` — the
    old code's `group_id = signal.symbol` bug (fixed at [4.8]) is exactly the
    failure mode of using a natural key as an identity key when that key
    later needs to not be unique. Two slots that happen to share a symbol
    must never collide.
    """
    slot_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    symbol: str = ""
    strategy_id: str = "VWAP_v1"
    enabled: bool = True

    # [per-slot] THIS slot's own risk settings, as RiskParams field names:
    # risk_per_trade_pct, max_daily_trades, max_daily_drawdown_pct,
    # max_weekly_drawdown_pct, min_rr, tp_count/tp*_rr, be_*, trail_*,
    # slot_brake_r ... Anything absent falls back to the account defaults in
    # RiskParams, which is what a NEW slot starts from rather than a rule it
    # must obey: the slot runs on its own RiskEngine and CircuitBreaker, so its
    # limits count only its own trades (risk/slot_book.py, and
    # implementation/PER-SLOT-RISK-DESIGN-2026-09-19.md). The named fields below
    # are the older, narrower form of the same thing and still win over this.
    risk: dict = field(default_factory=dict)

    # ── Per-slot overrides — None means "inherit the global RiskParams /
    # strategy default", exactly like every other None-defaulted override
    # field elsewhere in this codebase (see e.g. RiskParams.min_sl_pips's own
    # "activating an unrequested floor by default" reasoning — same principle
    # here: a slot with no explicit override must reproduce global behaviour
    # exactly, not silently apply some other default). ──
    risk_per_trade_pct: float | None = None
    max_trades_per_day: int | None = None
    max_positions_per_symbol: int | None = None
    max_losses_per_day: int | None = None
    tp1_rr: float | None = None
    """[17.1] Per-slot take-profit R:R — i.e. per symbol AND per strategy.

    Measurement (research/16, 285 cells / 23,989 trades) showed R:R is the
    single largest determinant of a cell's outcome, and that the best value is
    NOT uniform: DriftJumpAlpha on Crash 1000 wants 1:3 (halves drawdown
    37%->23% for a fifth of the return), BiasIFVG on USOUSD wants 1:5, and on
    FundedNext higher R:R is monotonically WORSE while on Deriv it is better.
    A single global `tp1_rr` cannot express any of that.

    Resolution order (first non-None wins):
        slot.tp1_rr -> tp1_rr_overrides_by_strategy[strategy_id] -> risk.tp1_rr

    None = inherit, the same convention as every other field on this class."""
    tp_count: int | None = None
    """[17.1] Per-slot take-profit count. None = inherit `risk.tp_count`."""
    strategy_params_override: dict = field(default_factory=dict)
    """
    Sparse per-field overrides merged onto the resolved strategy's own Params
    dataclass for THIS slot only (e.g. `{"tp1_rr_override": 0.5}` for a
    DriftJumpAlpha slot that wants a tighter target than every other
    DriftJumpAlpha slot). Empty dict = no overrides, use the strategy's
    global Params unchanged.
    """

    use_measured_params: bool = True
    """True: the measured per-symbol parameters (strategy_defaults.SYNTH_SLOT_PARAMS)
    are laid onto this slot's strategy params before its own override — the
    Backtester's "Use the measured settings for this symbol" box ticked. False:
    the slot runs the strategy's Settings block as saved (plus its own
    override), which is what the Backtester runs with that box unticked. The
    two paths configure the engine identically either way."""

    # ── the give-back rule (backend/risk/giveback.py) ────────────────────
    #
    # "It was 3R up and it gave it all back." A hard, unlearned rule checked on
    # every price update rather than once a bar, because the thing it protects
    # against happens inside a bar.
    #
    # OFF by default and conservative when on: it arms only once the trade has
    # PEAKED at `giveback_arm_at_r`, so it can never turn a winner into a
    # loser - only a big winner into a smaller one. That caution is not
    # theoretical. Break-even at 1.5R turned 16 of 113 BTCUSD trades into
    # BE_SL exits the research never took, and trailing measured actively
    # harmful on several shipped strategies. This is the same class of
    # intervention, so it is opt-in per slot and meant to be compared.
    giveback_enabled: bool = False
    giveback_arm_at_r: float = 2.0
    giveback_pct: float = 50.0
    giveback_floor_r: float = 0.0

    supervising_agents: list = field(default_factory=list)
    """[4.9] RL agents allowed to CLOSE or tighten this slot's trades early.

    Strategy ids as the registry knows them (`RL::<name>@<version>`), and only
    agents whose charter is APPROVED are ever registered — so an id that is not
    in the registry is skipped with a warning rather than silently ignored.

    Default EMPTY, and that is the important part: an agent does not start
    supervising a slot because it exists, or because it was trained on the same
    symbol. It supervises only the slots named here, and only the strategies and
    symbols its own frozen `AgentSpec` permits.

    A supervisor never opens a position, never sizes one and cannot widen a
    stop — there is no action for it. The owning strategy's own exit is asked
    first and wins. So the whole exposure this setting creates is one failure
    mode: a trade cut earlier than the measured rule would have cut it. That is
    exactly what the supervisor gate measures (beats unsupervised, harms no
    strategy, closed-early mean R at or below let-run mean R, >=100 trades), and
    it is why this is off until someone turns it on deliberately.
    """

    # Carried over from InstrumentSettings — same meaning, same field names,
    # so the 12.4 migration is a direct 1:1 copy for these two.
    max_lot_override: float | None = None
    custom_sl_buffer: float | None = None
    notes: str = ""


# ─────────────────────────────────────────────────────────────────────────────
# PROP FIRM SETTINGS
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class PropFirmParams:
    """
    Prop Firm / Broker account configuration.
    Manually configured per firm (FundedNext, FIVR, FundedPeace, Exness, FBS, etc.).
    Drawdown fields are HARD CIRCUIT BREAKERS when account_mode = 'prop_firm'.
    max_risk_hard_cap_pct is in RiskParams — active for ALL modes.
    All fields are user-configurable from the Settings UI.
    """
    account_mode: Literal["personal", "prop_firm"] = "personal"
    firm_name: str = ""                    # e.g. "FundedNext", "FIVR", "Exness"
    challenge_type: str = "none"           # Free text: "1-step", "2-step", "express", etc.
    account_size: float = 10000.0
    initial_balance: float = 10000.0

    # Drawdown configuration
    drawdown_type: Literal["static", "trailing"] = "trailing"
    max_daily_loss_pct: float = 5.0          # Daily drawdown limit (%)
    max_total_drawdown_pct: float = 10.0     # Overall drawdown from peak/initial (%)
    drawdown_uses_equity: bool = True        # True = floating equity; False = closed balance

    # Trading rules
    overnight_holding_allowed: bool = True
    weekend_holding_allowed: bool = True
    news_trading_allowed: bool = True
    news_blackout_before_min: int = 15       # Minutes before high-impact event
    news_blackout_after_min: int = 45        # Minutes after high-impact event

    # Lot caps (per-symbol overrides)
    max_lot_sizes: dict[str, float] = field(default_factory=dict)
    default_max_lot: float | None = None
    """
    [3.10/E7] Replaces prop_firm_validator.py's hardcoded 999.0 default lot cap
    (applied to any symbol not listed in max_lot_sizes). None = no cap.
    """

    # Position limits — [3.10/E7] replace prop_firm_validator.py's hardcoded 5/13.
    max_positions_per_symbol: int = 5
    max_total_positions: int = 13

    # Challenge pass conditions
    profit_target_pct: float = 0.0           # 0 = no target (personal accounts)
    min_trading_days: int = 0                # 0 = no minimum
    trading_day_rule: Literal["ANY_TRADE", "ANY_CLOSED", "PROFIT_PCT"] = "ANY_TRADE"
    """
    [3.11/E8] Replaces prop_firm_validator.py's hardcoded 0.005 (0.5%) trading-day
    threshold. ANY_TRADE = a day counts once a trade opens (today's behaviour
    approximated). ANY_CLOSED = a day counts once a trade closes. PROFIT_PCT = a
    day counts only once realised profit that day exceeds trading_day_profit_pct.
    """
    trading_day_profit_pct: float = 0.5


# ─────────────────────────────────────────────────────────────────────────────
# FULL USER CONFIGURATION
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class UserConfig:
    """Legacy base structure."""
    user_id:    str = ""
    risk:       RiskParams = field(default_factory=RiskParams)
    
    mt5_account: int  = 0
    mt5_server:  str  = ""
    magic_base:  int  = 1001

    llm_provider: Literal["claude", "openai", "gemini", "none"] = "none"
    llm_model:    str  = ""
    llm_auto_analyze_live:     bool = False
    llm_auto_analyze_backtest: bool = False

    notify_trade_open:     bool = True
    notify_trade_close:    bool = True
    notify_sl_hit:         bool = True
    notify_be_applied:     bool = True
    notify_daily_limit:    bool = True
    notify_signal:         bool = False
    notify_daily_summary:  bool = True
    notify_llm_ready:      bool = True

    telegram_bot_token:    str  = ""
    telegram_chat_id:      str  = ""

    backtest_auto_save:    bool = False

    def to_dict(self) -> dict:
        import dataclasses
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "UserConfig":
        risk_data = data.pop("risk", {})
        
        import dataclasses
        known_fields = {f.name for f in dataclasses.fields(cls)}
        filtered_data = {k: v for k, v in data.items() if k in known_fields}
        
        config = cls(**filtered_data)
        config.risk = RiskParams(**_sync_trail_rr_aliases(risk_data))
        return config



def _slot_strategy_params(slot_data: dict) -> dict:
    """A saved slot with its strategy parameters where InstrumentSlot keeps them.

    The slot editor (Settings > Strategy, and the Backtester) saves a slot's own
    strategy parameters as `strategy_params`; InstrumentSlot's field is
    `strategy_params_override`, and filter_kwargs drops every key that is not a
    field. So every per-symbol strategy setting was silently discarded on load
    and the live bot ran the shared defaults - a slot saved with
    max_daily_risk_pct 20 logged "max_daily_risk_pct (4%) would be exceeded"
    (2026-10-27). The editor's `strategy_params` is the current value, so it
    wins over an older `strategy_params_override` key by key."""
    if not isinstance(slot_data, dict) or not isinstance(slot_data.get("strategy_params"), dict):
        return slot_data
    out = dict(slot_data)
    out["strategy_params_override"] = {**(out.get("strategy_params_override") or {}), **out["strategy_params"]}
    return out


def _sync_trail_rr_aliases(risk_data: dict) -> dict:
    """[17.4] Keep `trail_trigger_rr` and `trail_activation_rr` in agreement.

    These are two names for one setting: the UI shows `trail_trigger_rr`, the
    engine reads `trail_activation_rr`. Nothing propagated between them, so
    saving "trail at 1R" from the UI left the engine still arming at 2.0 — the
    trail behaved differently from what the user configured, silently. The
    existing validator only WARNED about the mismatch; a warning does not stop a
    live position trailing from the wrong level.

    Whichever key the caller actually supplied wins. If both are supplied and
    disagree, `trail_trigger_rr` (the one a user can actually see and edit) is
    authoritative and is copied onto `trail_activation_rr`.
    """
    if not isinstance(risk_data, dict):
        return risk_data
    has_trigger = "trail_trigger_rr" in risk_data
    has_activation = "trail_activation_rr" in risk_data
    if has_trigger and not has_activation:
        risk_data["trail_activation_rr"] = risk_data["trail_trigger_rr"]
    elif has_activation and not has_trigger:
        risk_data["trail_trigger_rr"] = risk_data["trail_activation_rr"]
    elif has_trigger and has_activation:
        risk_data["trail_activation_rr"] = risk_data["trail_trigger_rr"]
    return risk_data




@dataclass
class UserConfigV2(UserConfig):
    """
    Extended UserConfig with instrument settings and multi-strategy support.
    """
    instrument_settings: list[InstrumentSettings] = None
    """DEPRECATED [12.3] — see InstrumentSettings' own docstring. Use `instrument_slots` for anything new."""
    instrument_slots: list[InstrumentSlot] = None
    """[12.1/12.3/Part14] The authoritative symbol+strategy configuration — see InstrumentSlot."""
    drift_jump_alpha: DriftJumpAlphaParams = field(default_factory=DriftJumpAlphaParams)
    boom_drift_jump: BoomDriftJumpParams = field(default_factory=BoomDriftJumpParams)
    vwap: VWAPParams = field(default_factory=VWAPParams)
    orb: ORBParams = field(default_factory=ORBParams)
    trend_breakout: TrendBreakoutParams = field(default_factory=TrendBreakoutParams)
    fib_trend: FibTrendParams = field(default_factory=FibTrendParams)
    overnight_session: OvernightSessionParams = field(default_factory=OvernightSessionParams)
    kronos_strategy: KronosStrategyParams = field(default_factory=KronosStrategyParams)
    rq_nq_precision: RQNQPrecisionParams = field(default_factory=RQNQPrecisionParams)
    rq_ny_orb: RQNYORBParams = field(default_factory=RQNYORBParams)
    rq_crazy_orb: RQCrazyORBParams = field(default_factory=RQCrazyORBParams)
    rq_t_mean_reversion: RQTMeanReversionParams = field(default_factory=RQTMeanReversionParams)
    rq_charles_monger: RQCharlesMongerParams = field(default_factory=RQCharlesMongerParams)
    rq_flash_trigger_orb: RQFlashTriggerORBParams = field(default_factory=RQFlashTriggerORBParams)
    rq_scarface_orb: RQScarfaceORBParams = field(default_factory=RQScarfaceORBParams)
    rq_ivb: RQIVBParams = field(default_factory=RQIVBParams)
    rq_giga_orb: RQGigaORBParams = field(default_factory=RQGigaORBParams)
    rq_sigma_breakout: RQSigmaBreakoutParams = field(default_factory=RQSigmaBreakoutParams)
    ql_ibs: QLIBSParams = field(default_factory=QLIBSParams)
    ql_dipbuy: QLDipBuyParams = field(default_factory=QLDipBuyParams)
    ql_gold_macro: QLGoldMacroParams = field(default_factory=QLGoldMacroParams)
    vid_zero_loss: VIDZeroLossParams = field(default_factory=VIDZeroLossParams)
    rq_daily_vwap: RQDailyAnchoredVWAPParams = field(default_factory=RQDailyAnchoredVWAPParams)
    rq_friday_revisit: RQFridayRevisitParams = field(default_factory=RQFridayRevisitParams)
    rq_m30_orb: RQM30ORBParams = field(default_factory=RQM30ORBParams)
    rq_sr_sweep: RQSRSweepParams = field(default_factory=RQSRSweepParams)
    zero_loss_boom_crash: ZeroLossBoomCrashParams = field(default_factory=ZeroLossBoomCrashParams)
    av_golden_engulf_flip: _av.AVGoldenEngulfFlipParams = field(default_factory=_av.AVGoldenEngulfFlipParams)
    av_golden_twin_absorb: _av.AVGoldenTwinAbsorbParams = field(default_factory=_av.AVGoldenTwinAbsorbParams)
    av_nasdaq_rejection_flip: _av.AVNasdaqRejectionFlipParams = field(default_factory=_av.AVNasdaqRejectionFlipParams)
    av_sp_fresh_doji: _av.AVSPFreshDojiParams = field(default_factory=_av.AVSPFreshDojiParams)
    av_sp_twin_rejection: _av.AVSPTwinRejectionParams = field(default_factory=_av.AVSPTwinRejectionParams)
    av_silver_absorb_flip: _av.AVSilverAbsorbFlipParams = field(default_factory=_av.AVSilverAbsorbFlipParams)
    av_dow_big_trade_pin: _av.AVDowBigTradePinParams = field(default_factory=_av.AVDowBigTradePinParams)
    av_dow_absorption_zone: _av.AVDowAbsorptionZoneParams = field(default_factory=_av.AVDowAbsorptionZoneParams)
    av_nasdaq_prev_day_doji: _av.AVNasdaqPrevDayDojiParams = field(default_factory=_av.AVNasdaqPrevDayDojiParams)
    av_dow_doji_retest: _av.AVDowDojiRetestParams = field(default_factory=_av.AVDowDojiRetestParams)
    av_oil_trend_engulf: _av.AVOilTrendEngulfParams = field(default_factory=_av.AVOilTrendEngulfParams)
    av_oil_retest_doji: _av.AVOilRetestDojiParams = field(default_factory=_av.AVOilRetestDojiParams)
    av_nikkei_trend_engulf: _av.AVNikkeiTrendEngulfParams = field(default_factory=_av.AVNikkeiTrendEngulfParams)
    av_dax_retest_rejection: _av.AVDAXRetestRejectionParams = field(default_factory=_av.AVDAXRetestRejectionParams)
    av_cable_liquidity_sweep: _av.AVCableLiquiditySweepParams = field(default_factory=_av.AVCableLiquiditySweepParams)
    spike_resumption: SpikeResumptionParams = field(default_factory=SpikeResumptionParams)
    synth: SynthParams = field(default_factory=SynthParams)
    prop_firm: PropFirmParams = field(default_factory=PropFirmParams)

    @classmethod
    def from_dict(cls, data: dict) -> "UserConfigV2":
        risk_data = data.pop("risk", {})
        instrument_data = data.pop("instrument_settings", None)
        instrument_slots_data = data.pop("instrument_slots", None)
        drift_jump_alpha_data = data.pop("drift_jump_alpha", {})
        boom_drift_jump_data = data.pop("boom_drift_jump", {})
        vwap_data = data.pop("vwap", {})
        orb_data = data.pop("orb", {})
        overnight_session_data = data.pop("overnight_session", {})
        kronos_strategy_data = data.pop("kronos_strategy", {})
        rq_nq_precision_data = data.pop("rq_nq_precision", {})
        rq_ny_orb_data = data.pop("rq_ny_orb", {})
        rq_crazy_orb_data = data.pop("rq_crazy_orb", {})
        rq_t_mean_reversion_data = data.pop("rq_t_mean_reversion", {})
        rq_charles_monger_data = data.pop("rq_charles_monger", {})
        rq_flash_trigger_orb_data = data.pop("rq_flash_trigger_orb", {})
        rq_scarface_orb_data = data.pop("rq_scarface_orb", {})
        rq_ivb_data = data.pop("rq_ivb", {})
        rq_giga_orb_data = data.pop("rq_giga_orb", {})
        rq_sigma_breakout_data = data.pop("rq_sigma_breakout", {})
        ql_ibs_data = data.pop("ql_ibs", {})
        ql_dipbuy_data = data.pop("ql_dipbuy", {})
        ql_gold_macro_data = data.pop("ql_gold_macro", {})
        vid_zero_loss_data = data.pop("vid_zero_loss", {})
        rq_daily_vwap_data = data.pop("rq_daily_vwap", {})
        rq_friday_revisit_data = data.pop("rq_friday_revisit", {})
        rq_m30_orb_data = data.pop("rq_m30_orb", {})
        rq_sr_sweep_data = data.pop("rq_sr_sweep", {})
        zero_loss_boom_crash_data = data.pop("zero_loss_boom_crash", {})
        av_data = {k: data.pop(k, None) or {} for k in AV_SECTIONS}
        trend_breakout_data = data.pop("trend_breakout", {})
        fib_trend_data = data.pop("fib_trend", {})
        spike_resumption_data = data.pop("spike_resumption", {})
        synth_data = data.pop("synth", {})
        # BiasIFVG_v1 was removed 2026-10-19: a saved config may still carry its
        # block, which is dropped here rather than failing the load.
        data.pop("bias_ifvg", None)
        prop_firm_data = data.pop("prop_firm", {})
        import dataclasses
        known_fields = {f.name for f in dataclasses.fields(cls)}
        filtered_data = {k: v for k, v in data.items() if k in known_fields}
        
        config = cls(**filtered_data)
        
        def filter_kwargs(dataclass_type, data_dict):
            if not isinstance(data_dict, dict): return {}
            known = {f.name for f in dataclasses.fields(dataclass_type)}
            return {k: v for k, v in data_dict.items() if k in known}

        config.risk = RiskParams(**filter_kwargs(RiskParams, _sync_trail_rr_aliases(risk_data)))
        config.drift_jump_alpha = DriftJumpAlphaParams(**filter_kwargs(DriftJumpAlphaParams, drift_jump_alpha_data))
        config.boom_drift_jump = BoomDriftJumpParams(**filter_kwargs(BoomDriftJumpParams, boom_drift_jump_data))
        config.vwap = VWAPParams(**filter_kwargs(VWAPParams, vwap_data))
        config.orb = ORBParams(**filter_kwargs(ORBParams, orb_data))
        config.trend_breakout = TrendBreakoutParams(**filter_kwargs(TrendBreakoutParams, trend_breakout_data))
        config.fib_trend = FibTrendParams(**filter_kwargs(FibTrendParams, fib_trend_data))
        config.overnight_session = OvernightSessionParams(**filter_kwargs(OvernightSessionParams, overnight_session_data))
        config.kronos_strategy = KronosStrategyParams(**filter_kwargs(KronosStrategyParams, kronos_strategy_data))
        config.rq_nq_precision = RQNQPrecisionParams(**filter_kwargs(RQNQPrecisionParams, rq_nq_precision_data))
        config.rq_ny_orb = RQNYORBParams(**filter_kwargs(RQNYORBParams, rq_ny_orb_data))
        config.rq_crazy_orb = RQCrazyORBParams(**filter_kwargs(RQCrazyORBParams, rq_crazy_orb_data))
        config.rq_t_mean_reversion = RQTMeanReversionParams(**filter_kwargs(RQTMeanReversionParams, rq_t_mean_reversion_data))
        config.rq_charles_monger = RQCharlesMongerParams(**filter_kwargs(RQCharlesMongerParams, rq_charles_monger_data))
        config.rq_flash_trigger_orb = RQFlashTriggerORBParams(**filter_kwargs(RQFlashTriggerORBParams, rq_flash_trigger_orb_data))
        config.rq_scarface_orb = RQScarfaceORBParams(**filter_kwargs(RQScarfaceORBParams, rq_scarface_orb_data))
        config.rq_ivb = RQIVBParams(**filter_kwargs(RQIVBParams, rq_ivb_data))
        config.rq_giga_orb = RQGigaORBParams(**filter_kwargs(RQGigaORBParams, rq_giga_orb_data))
        config.rq_sigma_breakout = RQSigmaBreakoutParams(**filter_kwargs(RQSigmaBreakoutParams, rq_sigma_breakout_data))
        config.ql_ibs = QLIBSParams(**filter_kwargs(QLIBSParams, ql_ibs_data))
        config.ql_dipbuy = QLDipBuyParams(**filter_kwargs(QLDipBuyParams, ql_dipbuy_data))
        config.ql_gold_macro = QLGoldMacroParams(**filter_kwargs(QLGoldMacroParams, ql_gold_macro_data))
        config.vid_zero_loss = VIDZeroLossParams(**filter_kwargs(VIDZeroLossParams, vid_zero_loss_data))
        config.rq_daily_vwap = RQDailyAnchoredVWAPParams(**filter_kwargs(RQDailyAnchoredVWAPParams, rq_daily_vwap_data))
        config.rq_friday_revisit = RQFridayRevisitParams(**filter_kwargs(RQFridayRevisitParams, rq_friday_revisit_data))
        config.rq_m30_orb = RQM30ORBParams(**filter_kwargs(RQM30ORBParams, rq_m30_orb_data))
        config.rq_sr_sweep = RQSRSweepParams(**filter_kwargs(RQSRSweepParams, rq_sr_sweep_data))
        config.zero_loss_boom_crash = ZeroLossBoomCrashParams(**filter_kwargs(ZeroLossBoomCrashParams, zero_loss_boom_crash_data))
        config.spike_resumption = SpikeResumptionParams(**filter_kwargs(SpikeResumptionParams, spike_resumption_data))
        config.synth = SynthParams(**filter_kwargs(SynthParams, synth_data))
        config.prop_firm = PropFirmParams(**filter_kwargs(PropFirmParams, prop_firm_data))
        for k, pcls in AV_SECTIONS.items():
            setattr(config, k, pcls(**filter_kwargs(pcls, av_data[k] if isinstance(av_data[k], dict) else {})))
        

        if instrument_data:
            config.instrument_settings = [InstrumentSettings(**filter_kwargs(InstrumentSettings, i)) for i in instrument_data]
        else:
            config.instrument_settings = []

        # [12.4/Part14] Migration: a saved config from before instrument_slots
        # existed carries only instrument_settings. Auto-migrate it to one
        # slot per entry so upgrading never drops a running bot's settings —
        # this runs EVERY load, not just once, so it stays correct even if
        # the DB row is never re-saved. `slot_id` is derived deterministically
        # (uuid5 of symbol+strategy_id, not a fresh uuid4 each load) so the
        # same old-format config always migrates to the SAME slot identity —
        # a fresh random id on every load would make circuit-breaker/UI state
        # keyed by slot_id appear to be a "new slot" on every config reload.
        if instrument_slots_data:
            config.instrument_slots = [InstrumentSlot(**filter_kwargs(InstrumentSlot, _slot_strategy_params(s)))
                                       for s in instrument_slots_data]
        elif config.instrument_settings:
            config.instrument_slots = [
                InstrumentSlot(
                    slot_id=uuid.uuid5(uuid.NAMESPACE_OID, f"{s.symbol}:{s.strategy_id}").hex[:12],
                    symbol=s.symbol,
                    strategy_id=s.strategy_id,
                    enabled=s.enabled,
                    max_lot_override=s.max_lot_override,
                    custom_sl_buffer=s.custom_sl_buffer,
                    notes=s.notes,
                )
                for s in config.instrument_settings
            ]
        else:
            config.instrument_slots = []

        return config

    def __post_init__(self):
        if self.instrument_settings is None:
            self.instrument_settings = []
        if self.instrument_slots is None:
            # [12.4] Same migration as from_dict, for the direct-construction
            # path (e.g. `UserConfigV2(instrument_settings=[...])` in code/tests).
            self.instrument_slots = [
                InstrumentSlot(
                    slot_id=uuid.uuid5(uuid.NAMESPACE_OID, f"{s.symbol}:{s.strategy_id}").hex[:12],
                    symbol=s.symbol, strategy_id=s.strategy_id, enabled=s.enabled,
                    max_lot_override=s.max_lot_override, custom_sl_buffer=s.custom_sl_buffer,
                    notes=s.notes,
                )
                for s in self.instrument_settings
            ]
        if self.drift_jump_alpha is None:
            self.drift_jump_alpha = DriftJumpAlphaParams()
            self.boom_drift_jump = BoomDriftJumpParams()
        if self.vwap is None:
            self.vwap = VWAPParams()
        if self.orb is None:
            self.orb = ORBParams()
        if self.trend_breakout is None:
            self.trend_breakout = TrendBreakoutParams()
        if self.fib_trend is None:
            self.fib_trend = FibTrendParams()
        if self.overnight_session is None:
            self.overnight_session = OvernightSessionParams()
        if self.kronos_strategy is None:
            self.kronos_strategy = KronosStrategyParams()
        if self.rq_nq_precision is None:
            self.rq_nq_precision = RQNQPrecisionParams()
        if self.rq_ny_orb is None:
            self.rq_ny_orb = RQNYORBParams()
        if self.rq_crazy_orb is None:
            self.rq_crazy_orb = RQCrazyORBParams()
        if self.rq_t_mean_reversion is None:
            self.rq_t_mean_reversion = RQTMeanReversionParams()
        if self.rq_charles_monger is None:
            self.rq_charles_monger = RQCharlesMongerParams()
        if self.rq_flash_trigger_orb is None:
            self.rq_flash_trigger_orb = RQFlashTriggerORBParams()
        if self.rq_scarface_orb is None:
            self.rq_scarface_orb = RQScarfaceORBParams()
        if self.rq_ivb is None:
            self.rq_ivb = RQIVBParams()
        if self.rq_giga_orb is None:
            self.rq_giga_orb = RQGigaORBParams()
        if self.rq_sigma_breakout is None:
            self.rq_sigma_breakout = RQSigmaBreakoutParams()
        if self.ql_ibs is None:
            self.ql_ibs = QLIBSParams()
        if self.ql_dipbuy is None:
            self.ql_dipbuy = QLDipBuyParams()
        if self.ql_gold_macro is None:
            self.ql_gold_macro = QLGoldMacroParams()
        if self.vid_zero_loss is None:
            self.vid_zero_loss = VIDZeroLossParams()
        if self.rq_daily_vwap is None:
            self.rq_daily_vwap = RQDailyAnchoredVWAPParams()
        if self.rq_friday_revisit is None:
            self.rq_friday_revisit = RQFridayRevisitParams()
        if self.rq_m30_orb is None:
            self.rq_m30_orb = RQM30ORBParams()
        for k, pcls in AV_SECTIONS.items():
            if getattr(self, k, None) is None:
                setattr(self, k, pcls())
        if self.rq_sr_sweep is None:
            self.rq_sr_sweep = RQSRSweepParams()
        if self.spike_resumption is None:
            self.spike_resumption = SpikeResumptionParams()
        if self.synth is None:
            self.synth = SynthParams()
        if self.prop_firm is None:
            self.prop_firm = PropFirmParams()

    def get_risk_amount(self, account_balance: float, state=None) -> float:
        return account_balance * (self.risk.risk_per_trade_pct / 100)

    def validate_exit_ladder(self) -> list[str]:
        """
        Warn when a de-risking trigger sits at or below the take-profit it is
        supposed to follow.

        This is the collision that produced 0 take-profits across a 21-leg
        XAUUSD/APA run: `be_trigger_rr == tp1_rr` puts a level TOUCH and a limit
        FILL on the same price, and the touch is true one bar earlier. Break-even
        then armed before the partial it exists to protect could pay, every time.

        Same pattern as `validate_slot_position_caps` — informational warnings
        for the caller to surface, never raises, never blocks a save. The point
        is that this specific mistake is silent in the results (it looks like a
        strategy with no edge), so it has to be loud in the config.
        """
        warnings: list[str] = []
        r = self.risk

        # Only the TP levels actually in play. A 5-level grid with tp_count=1
        # has exactly one real target; warning about tp3_rr would be noise.
        tp_levels = [
            (i, getattr(r, f"tp{i}_rr", None))
            for i in range(1, max(1, int(r.tp_count or 1)) + 1)
        ]
        tp_levels = [(i, v) for i, v in tp_levels if v]

        # The hazard is COINCIDENCE, not ordering. Break-even is SUPPOSED to sit
        # below the take-profit it protects — that is its entire job. What breaks
        # is when the two land on the same R-multiple: a level touch is true on
        # the bar that reaches the price, a limit fill needs the next one, so the
        # touch wins and the target it was meant to follow never pays.
        #
        # An earlier version of this check flagged `be_trigger_rr <= tp1_rr`,
        # which fires on every correctly-ordered ladder (BE 2R, TP 5R) and told
        # the user their working config was broken. Tolerance is relative so it
        # scales: 2% of the TP level.
        def _collides(trigger: float, tp: float) -> bool:
            return abs(trigger - tp) <= max(0.02 * abs(tp), 1e-9)

        if r.be_mode in ("RR", "EITHER"):
            for i, tp in tp_levels:
                if _collides(r.be_trigger_rr, tp):
                    warnings.append(
                        f"Break-even arms at {r.be_trigger_rr}R and TP{i} sits at {tp}R — "
                        f"the same level. A price touch beats a limit fill by one bar, so "
                        f"break-even will pre-empt TP{i} and it may never pay. Separate the "
                        f"two, or set be_mode to TP_HIT."
                    )
                    break

        trail_rr = r.trail_activation_rr
        if r.trail_mode in ("RR", "EITHER") and trail_rr:
            for i, tp in tp_levels:
                if _collides(trail_rr, tp):
                    warnings.append(
                        f"Trailing activates at {trail_rr}R and TP{i} sits at {tp}R — the "
                        f"same level, so the trail can take the position out before TP{i} "
                        f"fills. Separate the two, or set trail_mode to TP_HIT."
                    )
                    break

        # Break-even above the LAST target is inert: the position is closed by
        # then, so break-even can never arm. Different failure, same category —
        # a setting that silently does nothing.
        if tp_levels and r.be_mode in ("RR", "EITHER"):
            last_i, last_tp = tp_levels[-1]
            if r.be_trigger_rr > last_tp:
                warnings.append(
                    f"Break-even arms at {r.be_trigger_rr}R but the final target TP{last_i} "
                    f"is at {last_tp}R — the position is already closed by then, so "
                    f"break-even never fires."
                )

        # The user-facing alias must agree with the value actually read, or the
        # UI shows one number while the engine uses another.
        if abs(r.trail_trigger_rr - r.trail_activation_rr) > 1e-9:
            warnings.append(
                f"trail_trigger_rr ({r.trail_trigger_rr}) and trail_activation_rr "
                f"({r.trail_activation_rr}) disagree. The engine reads "
                f"trail_activation_rr; the UI shows trail_trigger_rr."
            )

        return warnings

    def validate_slot_position_caps(self) -> list[str]:
        """
        [12.9/Part14] Cross-validation: a slot's own `max_positions_per_symbol`
        override may not, in aggregate across every ENABLED slot, push total
        possible concurrent positions past the global
        `max_concurrent_positions` — same error PATTERN as the existing
        risk_per_trade_pct-vs-max_risk_hard_cap_pct warning (Settings/Risk.jsx
        / Backtester.jsx): informational, not a hard save-blocker — this
        returns warning strings for the caller to surface, it never raises.

        Returns one message per offending slot (empty list = no issue).
        """
        warnings: list[str] = []
        enabled_slots = [s for s in (self.instrument_slots or []) if s.enabled]
        if not enabled_slots:
            return warnings

        global_cap = self.risk.max_concurrent_positions
        default_per_slot = self.risk.max_positions_per_symbol
        total_possible = sum(
            (s.max_positions_per_symbol if s.max_positions_per_symbol is not None else default_per_slot)
            for s in enabled_slots
        )
        if total_possible > global_cap:
            for s in enabled_slots:
                per_slot = s.max_positions_per_symbol if s.max_positions_per_symbol is not None else default_per_slot
                warnings.append(
                    f"Slot {s.slot_id} ({s.symbol}/{s.strategy_id}): max_positions_per_symbol={per_slot} "
                    f"contributes to a total of {total_possible} possible concurrent positions across all "
                    f"{len(enabled_slots)} enabled slots, exceeding max_concurrent_positions={global_cap}. "
                    f"Not every slot could reach its own cap simultaneously without breaching the global one."
                )

        # [P2.9] Two enabled slots on ONE symbol is the whole point of the slot
        # model — but each sizes independently at `risk_per_trade_pct`, so the
        # symbol carries N x that risk while every per-slot cap still reads as
        # satisfied. `max_net_direction_risk_pct` / `max_cluster_risk_pct` are
        # the controls for exactly this and both default to off, so the failure
        # is silent: nothing rejects, nothing warns, the account is simply
        # carrying multiples of the intended risk. Warn at the moment the
        # configuration first makes it possible.
        by_symbol: dict[str, list] = {}
        for s in enabled_slots:
            by_symbol.setdefault(s.symbol, []).append(s)
        stacked = {sym: ss for sym, ss in by_symbol.items() if len(ss) > 1}
        if stacked:
            net_cap = getattr(self.risk, "max_net_direction_risk_pct", None) or 0.0
            cluster_cap = getattr(self.risk, "max_cluster_risk_pct", None) or 0.0
            if net_cap <= 0 and cluster_cap <= 0:
                base = self.risk.risk_per_trade_pct
                for sym, ss in stacked.items():
                    worst = sum(
                        (s.risk_per_trade_pct if s.risk_per_trade_pct is not None else base)
                        for s in ss
                    )
                    warnings.append(
                        f"{sym} has {len(ss)} enabled slots "
                        f"({', '.join(s.strategy_id for s in ss)}). If they agree on direction the "
                        f"symbol carries up to {worst:.2f}% risk against a per-trade setting of "
                        f"{base:.2f}%, and neither max_net_direction_risk_pct nor "
                        f"max_cluster_risk_pct is set to bound it. Set one before running this live."
                    )
        return warnings

DEFAULT_USER_CONFIG = UserConfigV2()
