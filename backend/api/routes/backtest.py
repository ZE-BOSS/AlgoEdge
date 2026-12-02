"""
backend/api/routes/backtest.py

Backtest run, save/dismiss, load, delete endpoints.
Source: TradingBot_MasterPlan-2.md Section 6 — REST API
"""

# [T2.1 fix] asyncio is used at several points in this module (notably the
# off-loop _sanitize and json.dumps calls). It was only ever imported inside
# nested function scopes, so the module-level uses raised
# "name 'asyncio' is not defined" AFTER the simulation had already finished —
# the run completed, logged its P&L, then failed during finalisation and the
# result was discarded. Imported once, here, where every scope can see it.
import asyncio
import json
import time as _time_mod
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, selectinload

from backend.strategies.strategy_defaults import get_slot_tp1_rr_defaults
from backend.api.deps import get_current_user
from backend.data.database import get_db
from backend.data.models import BacktestRun, BacktestTrade, User
from backend.utils.logger import get_logger

try:
    from backend.data.redis_client import redis_client
    HAS_REDIS = True
except ImportError:
    HAS_REDIS = False
    redis_client = None


import time as _time

logger = get_logger(__name__)

from backend.services.replay_stream import ReplayStreamer, bar_from_row  # noqa: E402

# Ceiling on signals from one symbol in one run. Not a tuning knob — a circuit
# breaker. See the guard at its use site for what it protects against.
MAX_SIGNALS_PER_RUN = 5000
from backend.services.log_stream import log_hub  # noqa: E402

USER_BACKTEST_STATE = {}  # Fallback in-memory persistence: user_id -> state
# A run that has not written its state for this long is treated as dead, so a
# crashed or abandoned run cannot lock the user out of starting another.
STALE_RUN_SECONDS = 15 * 60


# ── One definition of "what is heavy in a grouped trade" ──────────────────
# There were three independent, DIFFERENT strip lists in this file (the WS
# completion payload, the Redis mirror, and /latest_result). They drifted:
# /latest_result stripped chart_data/_m15/_m5 but NOT chart_data_h1 — the one
# field that is actually populated — and none of them touched `sub_trades`,
# where `original_signal` and `entry_confirmations` are repeated per leg.
# Measured on a 994-group run: 22.0 MB payload and 1,229 ms of main-thread
# parse in the browser, versus 2.6 MB and 105 ms once the legs are stripped too.
_TRADE_HEAVY = ("chart_data", "chart_data_h1", "chart_data_m15", "chart_data_m5")
# Zero frontend references (grepped).
_TRADE_UNUSED = ("gate_vector", "confluence_tags")
# Read only by the expanded-trade panel; re-fetched per trade on demand.
_TRADE_PANEL_ONLY = ("smc_data", "original_signal", "entry_confirmations")
# Above this many groups, shed the panel-only fields too. Ordinary runs keep
# full fidelity; only runs that would otherwise stall the tab go lean.
_LEAN_GROUP_THRESHOLD = 300
# Never read by the page, and the bulk of an in-memory trade: `best_exit` and
# `worst_exit` are whole copies of a leg, and every leg carries the strategy's
# full signal twice (`metadata`, and `original_signal` which holds it again). A
# 1-TP group therefore held the signal payload six times; on a 1,025-trade
# portfolio run the first page of trades could not arrive inside 60 s.
# `entry_snapshot_b64` is served per trade with the chart instead.
_DELIVERY_DROP = ("best_exit", "worst_exit", "metadata", "original_signal", "entry_snapshot_b64",
                  "_cache_key", "_last_known_close")


def _slim_groups(groups, drop_panel_only=None, extra=()):
    """
    Return `groups` with the heavy fields removed from each group AND each of
    its `sub_trades`. Builds new shallow dicts — never deepcopy, and never
    mutates the caller's list, which is the shared in-memory run state.

    `drop_panel_only=None` decides from the group count.
    """
    if not isinstance(groups, list):
        return groups
    if drop_panel_only is None:
        drop_panel_only = len(groups) > _LEAN_GROUP_THRESHOLD
    drop = _TRADE_HEAVY + _TRADE_UNUSED + tuple(extra)
    if drop_panel_only:
        drop = drop + _TRADE_PANEL_ONLY

    def _one(t):
        if not isinstance(t, dict):
            return t
        out = {k: v for k, v in t.items() if k not in drop}
        subs = out.get("sub_trades")
        if isinstance(subs, list):
            out["sub_trades"] = [
                {k: v for k, v in s.items() if k not in drop}
                if isinstance(s, dict) else s
                for s in subs
            ]
        return out

    return [_one(t) for t in groups]


def _redis_safe_state(state):
    """
    State minus the megabyte payloads, for the Redis mirror.

    [T2.1] chart_data / smc_data / replay / run_logs are re-derivable and are
    served from the in-memory copy by their own endpoints. Writing them into
    Redis made every SET a multi-hundred-MB serialise-and-write that could time
    out — and a failed SET left a STALE percentage pinned in Redis for the key's
    full 3600s TTL, which is one of the three causes of the "stuck at 95%" bug.

    Memory remains the source of truth; Redis only has to answer "is it done,
    and what were the headline numbers" after a process restart — so it always
    takes the leanest form (`_lean_result_view(for_mirror=True)`).
    """
    if not isinstance(state, dict):
        return state
    out = dict(state)
    res = out.get("result")
    if isinstance(res, dict):
        out["result"] = _lean_result_view(res, for_mirror=True)
    return out


async def _redis_state_payload(state) -> str:
    """The Redis mirror's JSON, built off the event loop."""
    import asyncio
    return await asyncio.to_thread(json.dumps, _redis_safe_state(state), default=str)


# ── Delivering a finished run to the page ────────────────────────────────────
# Measured 2026-09-15 on a portfolio-sized result (6 synthetic legs Jan–Sep 2026,
# 3,001 trades): /latest_result froze the event loop 7 s (FastAPI's
# jsonable_encoder 4.7 s + dumps 2.1 s) for a 13.7 MB body, 438,000 of whose
# numbers were the per-bar equity curve the page decimates to 500 points. The
# portfolio route also sanitised the run on the event loop and pushed it — every
# leg's chart slices included — through one WebSocket frame. The page sat on
# "Loading backtest details..." indefinitely.
_EQUITY_POINTS_MAX = 4000


def _downsample_curve(curve, max_points: int = _EQUITY_POINTS_MAX):
    """At most ~max_points points: each bucket's minimum and maximum in time
    order, plus the first and last point, so peaks and troughs survive."""
    if not isinstance(curve, list) or len(curve) <= max_points:
        return curve
    n = len(curve)
    buckets = max(1, max_points // 2)
    try:
        idx: list[int] = []
        for k in range(buckets):
            lo, hi = (k * n) // buckets, ((k + 1) * n) // buckets
            if hi <= lo:
                continue
            seg = curve[lo:hi]
            i_min = lo + min(range(hi - lo), key=seg.__getitem__)
            i_max = lo + max(range(hi - lo), key=seg.__getitem__)
            idx.extend(sorted({i_min, i_max}))
        if idx[0] != 0:
            idx.insert(0, 0)
        if idx[-1] != n - 1:
            idx.append(n - 1)
        return [curve[i] for i in idx]
    except TypeError:  # non-numeric points: plain stride
        step = -(-n // max_points)
        return curve[::step] + ([curve[-1]] if (n - 1) % step else [])


def _lean_result_view(src: dict, *, for_mirror: bool = False) -> dict:
    """What the page (or the Redis mirror) receives for a finished run. The full
    result stays in USER_BACKTEST_STATE for the per-trade chart, replay and save
    endpoints. Never mutates `src`."""
    if not isinstance(src, dict):
        return src
    skip = ("replay", "trades", "equity_curve", "grouped_trades", "run_logs")
    out = {k: v for k, v in src.items() if k not in skip}
    groups = src.get("grouped_trades")
    out["grouped_trades"] = (
        _slim_groups(groups, drop_panel_only=True if for_mirror else None, extra=_DELIVERY_DROP)
        if groups is not None else []
    )
    # Per-leg `trades` repeat grouped_trades[*].sub_trades and the results page
    # does not read them; only small runs keep them.
    legs = src.get("trades")
    if isinstance(legs, list) and not for_mirror and len(groups or []) <= _LEAN_GROUP_THRESHOLD:
        out["trades"] = _slim_groups(legs, extra=_DELIVERY_DROP)
    else:
        out["trades"] = []
        out["trades_omitted"] = len(legs) if isinstance(legs, list) else 0
    curve = src.get("equity_curve")
    out["equity_curve"] = _downsample_curve(curve)
    if isinstance(curve, list) and len(curve) > _EQUITY_POINTS_MAX:
        out["equity_curve_points"] = len(curve)
    out["run_logs"] = [] if for_mirror else (src.get("run_logs") or [])
    return out


def _latest_result_json(result: dict) -> bytes:
    return json.dumps(_lean_result_view(result), default=str).encode("utf-8")


# user id -> ((backtest_id, id(result dict)), serialised lean view)
_LATEST_RESULT_JSON: dict = {}


def _completion_envelope(result: dict) -> dict:
    """The "complete" WebSocket message: headline only. The page fetches the run
    from /latest_result when it hears this."""
    result = result or {}
    return {"type": "backtest_progress", "stage": "complete", "pct": 100,
            "backtest_id": result.get("backtest_id"), "total_trades": result.get("total_trades"),
            "final_balance": result.get("final_balance")}


# ── Paged delivery: summary first, trade groups in pages ─────────────────────
# /latest_result/summary + /latest_result/trades, and the saved-run equivalents.
# One response carrying every trade group was the "Loading backtest details..."
# that never finished on a remote link; each page is a small request instead.
_TRADE_PAGE_MAX = 500
_PAGE_DROP = _TRADE_HEAVY + _TRADE_UNUSED + ("smc_data",) + _DELIVERY_DROP
# A page stops growing past this (always at least one group) and tells the page
# where to continue, so no page is megabytes whatever a strategy stores on its trades.
_PAGE_BYTES_MAX = 1_500_000
_SUMMARY_JSON: dict = {}   # user id -> (result key, bytes)
_GROUP_INDEX: dict = {}    # user id -> (result key, {group_id: full group})


def _result_key(src: dict):
    return (src.get("backtest_id"), id(src))


def _cached(store: dict, user_id, src: dict, build):
    """`build()` once per run per user; a new run (or a state reloaded from
    Redis) replaces the entry."""
    key = _result_key(src)
    hit = store.get(user_id)
    if hit is not None and hit[0] == key:
        return hit[1]
    value = build()
    store[user_id] = (key, value)
    return value


def _page_slim_one(t):
    """A group for a trade page: no chart slices, zones, raw signal or snapshot
    (fetched per trade from /trade/{id}/chart); entry/exit confirmations stay."""
    if not isinstance(t, dict):
        return t
    out = {k: v for k, v in t.items() if k not in _PAGE_DROP}
    subs = out.get("sub_trades")
    if isinstance(subs, list):
        out["sub_trades"] = [{k: v for k, v in x.items() if k not in _PAGE_DROP} if isinstance(x, dict) else x
                             for x in subs]
    return out


def _page_slim(groups):
    return [_page_slim_one(t) for t in (groups or [])]


def _summary_view(src: dict) -> dict:
    """The finished run without its trade groups (see utils/progressiveResult.js)."""
    skip = ("replay", "trades", "equity_curve", "grouped_trades", "run_logs")
    out = {k: v for k, v in src.items() if k not in skip}
    groups = src.get("grouped_trades") or []
    legs = src.get("trades")
    out["grouped_trades"] = []
    out["trades"] = []
    out["trades_omitted"] = len(legs) if isinstance(legs, list) else 0
    out["trade_groups_total"] = len(groups)
    out["trades_paged"] = True
    curve = src.get("equity_curve")
    out["equity_curve"] = _downsample_curve(curve)
    if isinstance(curve, list) and len(curve) > _EQUITY_POINTS_MAX:
        out["equity_curve_points"] = len(curve)
    out["run_logs"] = src.get("run_logs") or []
    return out


def _page_bytes(items, offset: int, limit: int, total: int, backtest_id) -> bytes:
    """`items` (the groups from `offset` on) as one page of JSON bytes, cut at
    _PAGE_BYTES_MAX. `next_offset` is where the next page starts."""
    parts, size = [], 0
    for g in items:
        b = json.dumps(g, default=str).encode("utf-8")
        if parts and size + len(b) > _PAGE_BYTES_MAX:
            break
        parts.append(b)
        size += len(b) + 1
    head = json.dumps({"backtest_id": backtest_id, "offset": offset, "limit": limit, "total": total,
                       "count": len(parts), "next_offset": offset + len(parts)}, default=str).encode("utf-8")
    return head[:-1] + b', "groups": [' + b",".join(parts) + b"]}"


def _page_payload(groups: list, offset: int, limit: int, backtest_id, slim=None) -> bytes:
    offset = max(0, int(offset))
    limit = max(1, min(_TRADE_PAGE_MAX, int(limit)))
    window = groups[offset:offset + limit]
    return _page_bytes([slim(g) for g in window] if slim else window, offset, limit, len(groups), backtest_id)


# ── One trade's chart, on demand ─────────────────────────────────────────────
_CHART_TF_KEYS = {"M5": ("chart_data_m5", "chart_data"), "M15": ("chart_data_m15",), "H1": ("chart_data_h1",)}
_CHART_BARS_MAX = 400


def _epoch_of(v):
    from datetime import datetime as _dt, timezone as _tz
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, _dt):
        return (v if v.tzinfo else v.replace(tzinfo=_tz.utc)).timestamp()
    try:
        d = _dt.fromisoformat(str(v).replace("Z", "+00:00"))
        return (d if d.tzinfo else d.replace(tzinfo=_tz.utc)).timestamp()
    except Exception:
        return None


def _trim_candles(candles, entry, exit_, max_bars: int = _CHART_BARS_MAX):
    """At most `max_bars` candles around the trade — about two-thirds of the
    spare room before the entry."""
    if not isinstance(candles, list):
        return []
    if len(candles) <= max_bars:
        return candles
    import bisect
    try:
        times = [float(c["time"]) for c in candles]
    except Exception:
        return candles[-max_bars:]
    e = _epoch_of(entry)
    if e is None:
        return candles[-max_bars:]
    x = _epoch_of(exit_) or e
    i0 = bisect.bisect_left(times, e)
    i1 = bisect.bisect_right(times, x)
    spare = max(0, max_bars - (i1 - i0))
    lo = max(0, i0 - (spare * 2) // 3)
    hi = min(len(candles), max(i1, lo + max_bars))
    return candles[lo:hi]


def _trade_chart_payload(trade: dict, tf: str | None = None) -> dict:
    """With `tf`: that timeframe's candles only, trimmed around the trade, plus
    the panel fields a paged trade list leaves out. Without: the original
    all-timeframes shape."""
    entry = trade.get("entry_time_iso") or trade.get("entry_time")
    exit_ = trade.get("exit_time_iso") or trade.get("exit_time")

    def series(name):
        for key in _CHART_TF_KEYS.get(name, ()):
            if trade.get(key):
                return _trim_candles(trade.get(key), entry, exit_)
        return []

    out = {
        "available": [name for name, keys in _CHART_TF_KEYS.items() if any(trade.get(k) for k in keys)],
        "panel": {k: trade.get(k) for k in ("smc_data", "entry_confirmations", "exit_confirmations")
                  if trade.get(k) is not None},
        "sub_trades_panel": [
            {k: x.get(k) for k in ("entry_confirmations", "exit_confirmations", "confluence_score")
             if x.get(k) is not None}
            for x in (trade.get("sub_trades") or []) if isinstance(x, dict)
        ],
    }
    snapshot = trade.get("entry_snapshot_b64") or next(
        (x.get("entry_snapshot_b64") for x in (trade.get("sub_trades") or [])
         if isinstance(x, dict) and x.get("entry_snapshot_b64")), None)
    if snapshot:
        out["panel"]["entry_snapshot_b64"] = snapshot
    if tf:
        name = str(tf).upper()
        out["tf"] = name
        out["candles"] = series(name)
    else:
        out["chart_data"] = _trim_candles(trade.get("chart_data") or [], entry, exit_)
        out["chart_data_m15"] = series("M15")
        out["chart_data_m5"] = series("M5")
        out["chart_data_h1"] = series("H1")
    return out


# strategy_id -> the UserConfigV2 attribute holding that strategy's params.
# A map rather than an if/elif chain: the chain was duplicated in the
# single-symbol and portfolio paths, and adding a strategy to one but not the
# other silently dropped every tuned parameter for it — which is exactly what
# happened to the five synthetic strategies added in research/26.
STRATEGY_PARAM_SECTION: dict[str, str] = {
    "VWAP_v1": "vwap",
    "DriftJumpAlpha_v1": "drift_jump_alpha",
    "BoomDriftJump_v1": "boom_drift_jump",
    "ORB_v1": "orb",
    "TrendBreakout_v1": "trend_breakout",
    "FibTrend_v1": "fib_trend",
    "OvernightSession_v1": "overnight_session",
    "SpikeResumption_v1": "spike_resumption",
    "SpikeFade_v1": "synth",
    "RangeRevert_v1": "synth",
    "RangeBreakout_v1": "synth",
    "TrendDrift_v1": "synth",
    "KRONOS_v1": "kronos_strategy",
    "RQ_NQPrecision_v1": "rq_nq_precision",
    "RQ_TMeanReversion_v1": "rq_t_mean_reversion",
    "RQ_CharlesMonger_v1": "rq_charles_monger",
    "RQ_IVB_v1": "rq_ivb",
    "RQ_GigaORB_v1": "rq_giga_orb",
    "RQ_SigmaBreakout_v1": "rq_sigma_breakout",
    "QL_IBS_v1": "ql_ibs",
    "QL_DipBuy_v1": "ql_dipbuy",
    "QL_GoldMacro_v1": "ql_gold_macro",
    "VID_ZeroLoss_v1": "vid_zero_loss",
    "RQ_DailyVWAP_v1": "rq_daily_vwap",
    "RQ_FridayRevisit_v1": "rq_friday_revisit",
    "RQ_M30ORB_v1": "rq_m30_orb",
    "RQ_SRSweep_v1": "rq_sr_sweep",
    "ZeroLossBoomCrash_v32": "zero_loss_boom_crash",
}
# AlphaVantiq research presets (strategies/strategy_av, 27 Nov 2026)
from backend.strategies.strategy_av.level_pa import LEVEL_PRESETS as _AV_LEVEL  # noqa: E402
from backend.strategies.strategy_av.zone_flow import ZONE_PRESETS as _AV_ZONE  # noqa: E402

STRATEGY_PARAM_SECTION.update({sid: v[0] for sid, v in {**_AV_ZONE, **_AV_LEVEL}.items()})


async def load_saved_strategy_blocks(user_id: str) -> dict:
    """The user's saved strategy blocks (`apa`, `orb`, `drift_jump_alpha`, ...).

    A backtest builds a fresh UserConfigV2, whose strategy blocks are DATACLASS
    defaults. Live builds its engines from the saved config instead, so without
    this every parameter the user set in Settings but did not override on the
    slot ran at its default in the backtest and at the saved value live.
    """
    import json as _json

    from backend.data.database import async_session
    from backend.data.models import UserConfigModel

    try:
        async with async_session() as session:
            row = (await session.execute(
                select(UserConfigModel).where(UserConfigModel.user_id == user_id)
            )).scalar_one_or_none()
        if not row:
            return {}
        saved = _json.loads(row.config_json) or {}
    except Exception as exc:  # a backtest must still run without a saved config
        logger.warning(f"[BACKTEST] saved strategy blocks not loaded: {exc}")
        return {}

    sections = set(STRATEGY_PARAM_SECTION.values())
    return {name: saved[name] for name in sections
            if isinstance(saved.get(name), dict)}


async def load_saved_risk(user_id: str) -> dict:
    """The user's saved `risk` block, for the account-level simulation settings.

    `stop_fill_model` is the one that matters: a request that does not set it
    leaves None, and `build_stop_fill_model` then falls back to its own default
    — so a value chosen in Settings never reached a run. On Crash/Boom that
    setting is worth a factor of 2.5 on the result.
    """
    import json as _json

    from backend.data.database import async_session
    from backend.data.models import UserConfigModel

    try:
        async with async_session() as session:
            row = (await session.execute(
                select(UserConfigModel).where(UserConfigModel.user_id == user_id)
            )).scalar_one_or_none()
        if not row:
            return {}
        return (_json.loads(row.config_json) or {}).get("risk") or {}
    except Exception as exc:
        logger.warning(f"[BACKTEST] saved risk block not loaded: {exc}")
        return {}


# Simulation settings a run inherits from Settings when the request is silent.
SAVED_SIM_KEYS = ("stop_fill_model", "stop_fill_seed", "simulate_wicks",
                  "max_account_leverage", "max_margin_utilisation_pct")


def apply_saved_sim_settings(merged: dict, saved_risk: dict) -> None:
    """Request wins; otherwise the saved value; otherwise the dataclass default."""
    for key in SAVED_SIM_KEYS:
        if merged.get(key) is None and saved_risk.get(key) is not None:
            merged[key] = saved_risk[key]


def seed_strategy_blocks(config, saved_blocks: dict) -> None:
    """Write those saved blocks onto a fresh config, before any override."""
    for name, values in (saved_blocks or {}).items():
        block = getattr(config, name, None)
        if block is None:
            continue
        for key, value in (values or {}).items():
            if value is None or not hasattr(block, key):
                continue
            try:
                setattr(block, key, value)
            except Exception:  # a field that rejects this value
                continue


def apply_strategy_params(
    config, strategy_id: str, params: dict, symbol: str | None = None,
    use_measured_params: bool = True,
) -> list[str]:
    """Write `params` onto the config section owned by `strategy_id`.

    When `symbol` is given, the measured per-symbol values from
    `strategy_defaults.SYNTH_SLOT_PARAMS` are laid down FIRST and `params` is
    applied on top, so an explicit request value always wins.

    That per-symbol table was dead code: `get_synth_slot_params()` had no callers
    anywhere, in either the backtest or the live path. Every synthetic-index run
    therefore used the generic SynthParams defaults instead of the values the
    parameter search actually selected — on Crash 500 that is a 1.0x ATR stop
    being replaced by the generic 5.0x, a five-fold difference in stop distance
    and in position size. bot_service applies the same table at engine build, so
    both paths land on the same numbers.
    """
    section_name = STRATEGY_PARAM_SECTION.get(strategy_id)
    if not section_name:
        return list(params or {})
    block = getattr(config, section_name, None)
    if block is None:
        return list(params or {})

    # `use_measured_params=False` is the slot saying "run exactly what I set":
    # the measured per-symbol table is skipped, the same choice InstrumentSlot
    # offers live.
    if symbol and use_measured_params:
        from backend.strategies.strategy_defaults import get_synth_slot_params
        measured = get_synth_slot_params(symbol, strategy_id)
        if measured:
            for k, v in measured.items():
                if hasattr(block, k) and k not in (params or {}):
                    setattr(block, k, v)
            logger.info(
                f"[BACKTEST] {strategy_id} on {symbol}: applied measured per-symbol "
                f"params {measured} (SYNTH_SLOT_PARAMS)"
            )

    ignored = []
    for k, v in (params or {}).items():
        if hasattr(block, k):
            setattr(block, k, v)
        else:
            ignored.append(k)
    return ignored


router = APIRouter(prefix="/api", tags=["backtest"])


def _filter_run_logs(logs: list[dict], cap: int = 2000) -> list[dict]:
    """
    Task [I2]: a flat `logs[-100:]` slice discarded exactly the WARNING/ERROR
    entries that explain a run's behaviour (margin-ceiling truncation, hard-cap
    triggers, SL-floor widening) in favour of whatever INFO noise happened to be
    most recent. Keep every WARNING/ERROR (they are the diagnostic signal and are
    comparatively rare), then fill the remaining budget with an even sample of
    INFO/DEBUG entries so the log still reads as a coherent timeline.
    """
    if not logs:
        return []
    important = [l for l in logs if str(l.get("level", "")).upper() in ("WARNING", "ERROR", "CRITICAL")]
    other = [l for l in logs if str(l.get("level", "")).upper() not in ("WARNING", "ERROR", "CRITICAL")]

    if len(important) >= cap:
        # Even a WARNING/ERROR-only log exceeds the cap — keep the most recent ones.
        return important[-cap:]

    budget = cap - len(important)
    if len(other) > budget:
        step = len(other) / budget
        other = [other[int(i * step)] for i in range(budget)]

    merged = important + other
    merged.sort(key=lambda l: l.get("time", ""))
    return merged


class BulkBacktestRequest(BaseModel):
    ids: list[str]

def _bar_seconds(df: Any) -> float:
    import numpy as np
    import pandas as pd
    try:
        t = (df["time"].to_numpy(dtype=float) if "time" in df.columns
             else pd.DatetimeIndex(df.index).as_unit("s").asi8.astype(float))
        d = np.diff(t[:500])
        return float(np.median(d[d > 0])) if (d > 0).any() else 0.0
    except Exception:                                   # noqa: BLE001
        return 0.0


async def _with_m5_backfill(symbol: str, primary_tf: str, m1: Any, t0: Any, t1: Any):
    """MT5 keeps only ~7 weeks of M1, so on a longer run every older ambiguous
    bar fell back to the conservative same-bar guess - Crazy ORB (target 0.35x
    its stop) then showed 65% wins where TradingView and the M5 path show ~81%.
    Five-minute bars cover the months M1 does not: they settle most same-bar
    ambiguity on a 15-minute (or slower) strategy, and a five-minute bar that
    itself reaches both levels still falls back to the conservative guess."""
    import pandas as pd
    if primary_tf in ("M1", "M5"):
        return m1 if m1 is not None and len(m1) else None
    try:
        from backend.mt5.data_fetcher import DataFetcher
        m5 = await DataFetcher.get_data_range(symbol, "M5", t0.to_pydatetime(),
                                              (t1 + pd.Timedelta(days=1)).to_pydatetime())
    except Exception as exc:                            # noqa: BLE001
        logger.warning(f"[BACKTEST] intrabar M5 backfill fetch failed ({exc})")
        m5 = None
    if m5 is None or not len(m5):
        return m1 if m1 is not None and len(m1) else None
    if m1 is None or not len(m1):
        return m5

    def _t(df):
        return (df["time"].astype("int64") if "time" in df.columns
                else pd.Series(pd.DatetimeIndex(df.index).as_unit("s").asi8, index=df.index))
    first_m1 = int(_t(m1).min())
    older = m5[_t(m5).to_numpy() < first_m1]
    if not len(older):
        return m1
    cols = [c for c in ("time", "open", "high", "low", "close") if c in m1.columns and c in older.columns]
    return pd.concat([older[cols], m1[cols]], ignore_index=True)


async def _intrabar_minutes(req: Any, primary_tf: str, risk_config: dict, candles: Any):
    """One-minute bars for the run's span when intrabar resolution is on (see
    BacktestRequest.intrabar_resolution), else None. A failed fetch only
    falls back to the conservative same-bar guess - it never fails the run."""
    import pandas as pd
    want = getattr(req, "intrabar_resolution", None)
    if want is None:
        try:
            tp1 = float(risk_config.get("tp1_rr") or 0)
            want = 0 < tp1 < 1.0
        except (TypeError, ValueError):
            want = False
    if not want or primary_tf == "M1" or candles is None or not len(candles):
        return None
    if "time" in candles.columns:
        t0, t1 = pd.to_datetime(candles["time"].iloc[0], unit="s"), pd.to_datetime(candles["time"].iloc[-1], unit="s")
    else:
        t0, t1 = pd.Timestamp(candles.index[0]), pd.Timestamp(candles.index[-1])
    m1 = None
    try:
        from backend.mt5.data_fetcher import DataFetcher
        m1 = await DataFetcher.get_data_range(req.symbol, "M1", t0.to_pydatetime(),
                                              (t1 + pd.Timedelta(days=1)).to_pydatetime())
    except Exception as exc:                            # noqa: BLE001
        logger.warning(f"[BACKTEST] intrabar M1 fetch failed ({exc}); trying M5 bars")
    try:
        return await _with_m5_backfill(req.symbol, primary_tf, m1, t0, t1)
    except Exception as exc:                            # noqa: BLE001
        logger.warning(f"[BACKTEST] intrabar bars unavailable ({exc}); using the same-bar guess")
        return None


class BacktestRequest(BaseModel):
    strategy_id: str = "VWAP_v1"
    symbol: str
    start_date: str | None = None
    end_date: str | None = None
    # Raised from 5000 after measuring the live terminal (build 6140,
    # maxbars=100000): a 50,000-bar M5 request is served in full and reaches
    # back ~8.5 months, which is the window the optimization work needs.
    # M1 history is much shorter (~7 weeks) — prefer M5 as the primary TF
    # for long runs.
    candle_count: int = 50000
    initial_balance: float = 10000.0
    risk_config: dict[str, Any] = {}
    # Settle a bar that reaches the stop AND the target from one-minute bars
    # (backtester/intrabar.py). None = automatic: on for a strategy whose
    # target is smaller than its stop, where the conservative same-bar guess
    # decides the result (roboquant Crazy ORB: 65% win guessed, 79% from M1).
    intrabar_resolution: bool | None = None
    prop_firm: dict[str, Any] = {}
    # [per-slot] THIS slot's own risk settings, the same shape a portfolio row
    # sends (PortfolioSymbolConfig.risk). When present they are resolved through
    # risk/slot_book.resolve_slot_risk_config, exactly as the portfolio and the
    # live bot resolve the same slot — which is what makes a single run, a
    # portfolio leg and live agree. Empty = the flat fields below, as before.
    slot_risk: dict[str, Any] = {}
    # [4.9] RL agents allowed to CLOSE or tighten this run's trades early.
    # Strategy ids as the registry knows them (`RL::<name>@<version>`), and only
    # agents with an APPROVED charter are ever registered - so an id that is not
    # in the registry is reported rather than silently ignored.
    #
    # When this is non-empty the run reports THREE columns from ONE bar
    # sequence: unsupervised, supervised, and the difference. Two separate runs
    # would drift apart on the fills and on the risk engine's state, and the
    # difference between two drifted runs is not the supervisor's effect.
    supervising_agents: list[str] = []
    # As above, for the one slot this run tests.
    use_measured_params: bool = True
    # Whether this strategy's measured exits fill in what `slot_risk` leaves out.
    use_strategy_exit_defaults: bool = True
    # ── Dynamic Strategy Params ──
    strategy_params: dict[str, Any] = {}
    # ── Risk Params ──

    risk_per_trade_pct: float = 1.0
    min_rr: float = 3.0
    max_daily_drawdown_pct: float = 3.0
    max_weekly_drawdown_pct: float = 6.0
    max_concurrent_positions: int = 3
    max_positions_per_symbol: int = 1
    max_daily_trades: int = 5
    target_profit_enabled: bool = False
    max_daily_profit: float = 500.0
    max_weekly_profit: float = 2000.0
    # ── TP Config (defaults per spec: TP1=1:1, TP2=3:1, TP3=5:1) ──
    tp_count: int = 3
    tp1_rr: float = 1.0
    tp2_rr: float = 3.0
    tp3_rr: float = 5.0
    tp4_rr: float = 10.0
    tp5_rr: float = 15.0
    tp_splits: str = "30,25,20,15,10"
    # ── Break-Even ──
    be_trigger_rr: float = 1.0
    be_buffer_pips: float = 2.0
    # ── Trailing Stops ──
    trail_method_tp2: str = "ATR_TRAIL"
    trail_method_tp3: str = "STRUCTURE_TRAIL"
    trail_method_tp4: str = "ATR_TRAIL"
    trail_method_tp5: str = "STRUCTURE_TRAIL"
    atr_trail_multiplier: float = 1.5
    trail_pips: float = 15.0
    # ── Risk Safety Cap ──
    max_risk_hard_cap_pct: float = 3.0  # Absolute safety cap from PropFirmParams
    # ── Multi-Strategy Filters ──
    # None = use the strategy's measured default (see strategy_defaults.py).
    # Explicit True/False still wins.
    session_filter_enabled: bool | None = None
    # [L1-opt] Per-bar replay animation. On by default so the UI is
    # unchanged, but it is measurably expensive: the streamer retains a
    # dict per bar and emits WebSocket batches throughout the run. Measured
    # on APA/BTCUSD at 50k bars, the API loop cost ~1,005s against ~335s for
    # the same work without it. An automated sweep has no viewer, so it can
    # turn this off and get the run itself rather than the animation.
    replay_enabled: bool = True
    manual_bias_overrides: dict[str, Any] = {}
    # ── [Phase 2 sizing-truth] typed, optional — None resolves to the
    # RiskParams default inside risk/engine.py & position_sizer.py, so these
    # are real settings rather than only reachable via the untyped
    # risk_config passthrough dict. See core/config_schema.py::RiskParams.
    max_margin_utilisation_pct: float | None = None
    min_deployable_risk_pct: float | None = None
    min_stop_spread_multiple: float | None = None
    confluence_risk_tiers: list[tuple[int, float]] | None = None
    reject_below_confluence: bool | None = None
    post_split_risk_tolerance_pct: float | None = None
    exit_slippage_pips: float | str | None = None
    open_risk_weight: float | None = None
    allow_pyramiding: bool | None = None
    min_bars_between_entries: int | None = None
    max_account_leverage: float | None = None
    min_sl_pips: float | None = None
    # ── [Phase 4/5] backtest<->live parity + exit architecture ──
    sizing_basis: str | None = None
    be_spread_multiple: float | None = None
    trail_require_be_first: bool | None = None
    be_mode: str | None = None
    be_trigger_tp_level: int | None = None
    trail_method_tp1: str | None = None
    trail_mode: str | None = None
    trail_trigger_rr: float | None = None
    trail_trigger_tp_level: int | None = None
    tp_volume_pcts: list[float] | None = None
    # ── [Phase 9] Portfolio governor ──
    max_cluster_risk_pct: float | None = None
    max_net_direction_risk_pct: float | None = None
    symbol_cluster_overrides: dict[str, str] | None = None
    strategy_risk_budget_pct: dict[str, float] | None = None
    # ── Simulation Costs — broker-sourced by default ──
    # `None` (the default) means "NOT explicitly set by the user": the engine
    # resolves the value from backend.risk.broker_costs.get_broker_costs(),
    # which prefers live MT5 symbol data and falls back to asset-class averages.
    # These were previously `float = 0.0`, which made "unset" indistinguishable
    # from "deliberately zero" — so EVERY run was silently executed with zero
    # transaction costs, materially overstating every strategy's edge.
    # A caller that genuinely wants a costless run passes 0.0 explicitly, and any
    # previously-saved params_snapshot (which stores literal 0.0) replays
    # unchanged. The string "auto" is also accepted as an explicit request for
    # broker-sourced defaults.
    slippage_pips: float | str | None = None       # Entry/exit slippage per trade in pips
    commission_per_lot: float | str | None = None  # Round-turn commission in account currency per lot
    spread_pips: float | str | None = None         # Fixed spread cost applied at entry in pips
    # Overnight financing per lot per day, signed MT5-style (negative = charge).
    # Unset -> broker-sourced. Applied per rollover crossed on multi-day holds.
    swap_long_per_lot_per_day: float | str | None = None
    swap_short_per_lot_per_day: float | str | None = None
    # Broker minimum stop distance in pips, used to reject positions whose SL/TP
    # would be un-placeable at the actual fill price. Unset -> broker-sourced.
    stops_level_pips: float | str | None = None
    # ── Wick Simulation (BUG-9) ──
    simulate_wicks: bool = True      # Use OHLC shadow-weighted model for ambiguous SL/TP bars
    # [P1.2] How a breached stop fills. OFF reproduces pre-fix runs (fills at
    # the stop price) and must not be used to evaluate a strategy on a jump
    # instrument. CONSERVATIVE charges the measured mean overshoot;
    # EMPIRICAL samples the per-symbol quantile table. See fill_model.py.
    stop_fill_model: str | None = None
    stop_fill_seed: str | None = None
    # [P5.1] Volatility-targeted sizing. None = off, reproducing every
    # existing run exactly. See backend/risk/vol_target.py.
    vol_target_annual_pct: float | None = None
    vol_target_lookback_bars: int | None = None
    vol_target_min_scale: float | None = None
    vol_target_max_scale: float | None = None

def strategy_defaults_to_apply(req, strategy_defaults: dict) -> dict:
    """Which measured strategy defaults this request has NOT overridden.

    THIS IS WHY BACKTEST AND LIVE DISAGREED ON TRADE COUNT.

    The rule used to be `getattr(req, key) is None` — "the request left it
    unset". But every one of these fields has a non-None default on
    BacktestRequest, and the frontend form posts all of them on every run
    (Backtester.jsx sends `tp_count: form.tp_count` unconditionally). So
    `req.tp_count` was never None, and SpikeFade_v1's measured `tp_count: 1`
    was never applied to a backtest.

    Live used a different rule — bot_service asks whether the SAVED config still
    equals the shipped RiskParams default — and did apply it. The result was a
    backtest running three TP legs per signal against a live bot running one, so
    the same four setups showed as ~12 backtest trades and 4 live trades.

    The test is pydantic's `model_fields_set`: the fields the caller actually
    put in the payload, as opposed to the ones pydantic filled in. A field the
    request never mentioned takes the measured default; a field it did mention
    keeps the caller's value, even when that value happens to equal the shipped
    default.

    The Backtester form pre-fills these from the same measured defaults when a
    strategy is selected (see Backtester.jsx), so what the form shows is what
    runs — no silent substitution, and changing a field there still wins.
    """
    fields = getattr(type(req), "model_fields", None) or getattr(type(req), "__fields__", {})
    sent = getattr(req, "model_fields_set", None)
    if sent is None:  # pydantic v1
        sent = set(getattr(req, "__fields_set__", set()))
    explicit = req.risk_config or {}
    out = {}
    for key, value in strategy_defaults.items():
        if key == "session_filter_enabled":
            continue  # lives on the strategy params object, applied separately
        if key in explicit or key in sent:
            continue  # the caller chose this one
        if key not in fields:
            continue
        out[key] = value
    return out


class SaveBacktestRequest(BaseModel):
    backtest_data: dict[str, Any]
    save_mode: str = "FULL"  # "FULL" or "SUMMARY"


class PortfolioSymbolConfig(BaseModel):
    """Config for a single symbol/strategy pair in a portfolio backtest."""
    symbol: str
    strategy_id: str = "VWAP_v1"
    strategy_params: dict[str, Any] = {}
    # [12.8/Part14] Optional — when two rows share the same `symbol` under
    # different strategies, each needs its own slot_id so their candle data,
    # signals, and positions don't collide in PortfolioBacktestEngine's
    # internal dicts (which are keyed by slot, not bare symbol — see
    # portfolio_engine.py::run()'s symbol_map parameter). Unset = the route
    # derives one automatically from symbol+strategy_id.
    slot_id: str | None = None
    # [17.1] Per-row take-profit R:R and count. None = inherit the portfolio-wide
    # value. This is what makes a portfolio backtest able to give DriftJumpAlpha
    # on Crash 1000 a 1:3 target while BiasIFVG on USOUSD runs 1:5 in the SAME
    # run — research/16 measured those as materially different optima, and a
    # single shared tp1_rr could not express it.
    tp1_rr: float | None = None
    tp_count: int | None = None
    # Whether this row runs the measured per-symbol settings for its strategy,
    # or exactly the parameters above. Same switch InstrumentSlot has live.
    use_measured_params: bool = True
    # [per-slot] This slot's own risk settings — any RiskParams trading field
    # (risk_per_trade_pct, max_daily_trades, max_daily_drawdown_pct, break-even,
    # trailing, slot_brake_r, ...). They override the portfolio-wide values
    # below for THIS row only, and the row runs on its own RiskEngine and
    # CircuitBreaker, so nothing here reaches any other row
    # (implementation/PER-SLOT-RISK-DESIGN-2026-09-19.md).
    risk: dict[str, Any] = {}


class PortfolioBacktestRequest(BaseModel):
    """Request model for a portfolio (multi-symbol) backtest."""
    symbols: list[PortfolioSymbolConfig]
    # Risk knobs with no field of their own (trail_activation_rr, per-TP ATR trail
    # multipliers, min_stop_cost_multiple, ...), merged LAST like the single-symbol
    # request's risk_config — so a basket can run the account's saved settings.
    risk_config: dict[str, Any] = {}
    # Each strategy's measured exits (tp_count, tp1_rr, break-even, trailing) per
    # row, as the live bot applies them per signal. A row's own tp1_rr/tp_count
    # still wins. False = one portfolio-wide exit ladder for every strategy.
    use_strategy_exit_defaults: bool = True
    start_date: str | None = None
    end_date: str | None = None
    # Raised from 5000 after measuring the live terminal (build 6140,
    # maxbars=100000): a 50,000-bar M5 request is served in full and reaches
    # back ~8.5 months, which is the window the optimization work needs.
    # M1 history is much shorter (~7 weeks) — prefer M5 as the primary TF
    # for long runs.
    candle_count: int = 50000
    initial_balance: float = 10000.0
    prop_firm: dict[str, Any] = {}
    # ── Risk Params (shared across portfolio) ──

    risk_per_trade_pct: float = 1.0
    min_rr: float = 3.0
    max_daily_drawdown_pct: float = 3.0
    max_weekly_drawdown_pct: float = 6.0
    max_concurrent_positions: int = 5
    max_positions_per_symbol: int = 1
    max_daily_trades: int = 5
    target_profit_enabled: bool = False
    max_daily_profit: float = 500.0
    max_weekly_profit: float = 2000.0
    # ── TP Config ──
    tp_count: int = 3
    tp1_rr: float = 1.0
    tp2_rr: float = 3.0
    tp3_rr: float = 5.0
    tp4_rr: float = 10.0
    tp5_rr: float = 15.0
    tp_splits: str = "30,25,20,15,10"
    # ── Break-Even ──
    be_trigger_rr: float = 1.0
    be_buffer_pips: float = 2.0
    # ── Trailing Stops ──
    trail_method_tp2: str = "ATR_TRAIL"
    trail_method_tp3: str = "STRUCTURE_TRAIL"
    trail_method_tp4: str = "ATR_TRAIL"
    trail_method_tp5: str = "STRUCTURE_TRAIL"
    atr_trail_multiplier: float = 1.5
    trail_pips: float = 15.0
    # ── Risk Safety Cap ──
    max_risk_hard_cap_pct: float = 3.0  # Absolute safety cap from PropFirmParams
    # None = use the strategy's measured default (see strategy_defaults.py).
    # Explicit True/False still wins.
    session_filter_enabled: bool | None = None
    # [L1-opt] Per-bar replay animation. On by default so the UI is
    # unchanged, but it is measurably expensive: the streamer retains a
    # dict per bar and emits WebSocket batches throughout the run. Measured
    # on APA/BTCUSD at 50k bars, the API loop cost ~1,005s against ~335s for
    # the same work without it. An automated sweep has no viewer, so it can
    # turn this off and get the run itself rather than the animation.
    replay_enabled: bool = True
    # ── [Phase 2 sizing-truth] — see BacktestRequest above for field meanings.
    max_margin_utilisation_pct: float | None = None
    min_deployable_risk_pct: float | None = None
    min_stop_spread_multiple: float | None = None
    confluence_risk_tiers: list[tuple[int, float]] | None = None
    reject_below_confluence: bool | None = None
    post_split_risk_tolerance_pct: float | None = None
    exit_slippage_pips: float | str | None = None
    open_risk_weight: float | None = None
    allow_pyramiding: bool | None = None
    min_bars_between_entries: int | None = None
    max_account_leverage: float | None = None
    min_sl_pips: float | None = None
    # ── [Phase 4/5] backtest<->live parity + exit architecture ──
    sizing_basis: str | None = None
    be_spread_multiple: float | None = None
    trail_require_be_first: bool | None = None
    be_mode: str | None = None
    be_trigger_tp_level: int | None = None
    trail_method_tp1: str | None = None
    trail_mode: str | None = None
    trail_trigger_rr: float | None = None
    trail_trigger_tp_level: int | None = None
    tp_volume_pcts: list[float] | None = None
    # ── [Phase 9] Portfolio governor ──
    max_cluster_risk_pct: float | None = None
    max_net_direction_risk_pct: float | None = None
    symbol_cluster_overrides: dict[str, str] | None = None
    strategy_risk_budget_pct: dict[str, float] | None = None
    # ── Simulation Costs — broker-sourced by default ──
    # `None` (the default) means "NOT explicitly set by the user": the engine
    # resolves the value from backend.risk.broker_costs.get_broker_costs(),
    # which prefers live MT5 symbol data and falls back to asset-class averages.
    # These were previously `float = 0.0`, which made "unset" indistinguishable
    # from "deliberately zero" — so EVERY run was silently executed with zero
    # transaction costs, materially overstating every strategy's edge.
    # A caller that genuinely wants a costless run passes 0.0 explicitly, and any
    # previously-saved params_snapshot (which stores literal 0.0) replays
    # unchanged. The string "auto" is also accepted as an explicit request for
    # broker-sourced defaults.
    slippage_pips: float | str | None = None       # Entry/exit slippage per trade in pips
    commission_per_lot: float | str | None = None  # Round-turn commission in account currency per lot
    spread_pips: float | str | None = None         # Fixed spread cost applied at entry in pips
    # Overnight financing per lot per day, signed MT5-style (negative = charge).
    # Unset -> broker-sourced. Applied per rollover crossed on multi-day holds.
    swap_long_per_lot_per_day: float | str | None = None
    swap_short_per_lot_per_day: float | str | None = None
    # Broker minimum stop distance in pips, used to reject positions whose SL/TP
    # would be un-placeable at the actual fill price. Unset -> broker-sourced.
    stops_level_pips: float | str | None = None
    # ── Wick Simulation (BUG-9) ──
    simulate_wicks: bool = True      # Use OHLC shadow-weighted model for ambiguous SL/TP bars
    # [P1.2] How a breached stop fills. OFF reproduces pre-fix runs (fills at
    # the stop price) and must not be used to evaluate a strategy on a jump
    # instrument. CONSERVATIVE charges the measured mean overshoot;
    # EMPIRICAL samples the per-symbol quantile table. See fill_model.py.
    stop_fill_model: str | None = None
    stop_fill_seed: str | None = None
    # [P5.1] Volatility-targeted sizing. None = off, reproducing every
    # existing run exactly. See backend/risk/vol_target.py.
    vol_target_annual_pct: float | None = None
    vol_target_lookback_bars: int | None = None
    vol_target_min_scale: float | None = None
    vol_target_max_scale: float | None = None


async def reconcile_orphaned_runs() -> int:
    """
    Clear any backtest left marked "running" by a previous process.

    A backtest lives entirely inside one server process, but its status is
    persisted to Redis with a 1-hour TTL so the UI survives a page reload. Those
    two facts combine badly on restart: the process dies mid-run, the Redis key
    outlives it, and every client that asks then sees `status: "running"` for a
    run that no longer exists anywhere. The Backtester sits on "Stop Backtest"
    forever, refuses to start another, and shows no result — which is exactly
    the "everything hangs, I see nothing" symptom.

    Marked as an ERROR rather than deleted, so the UI can say what happened
    instead of silently forgetting a run the user was watching.

    Called once from the startup hook, before any request is served.
    """
    if not (HAS_REDIS and redis_client and redis_client.redis):
        return 0

    cleared = 0
    try:
        async for key in redis_client.redis.scan_iter(match="backtest_state:*"):
            try:
                raw = await redis_client.redis.get(key)
                if not raw:
                    continue
                state = json.loads(raw)
                if state.get("status") != "running":
                    continue
                state["status"] = "error"
                state["progress"] = {
                    "stage": "error",
                    "pct": 0,
                    "message": (
                        "The backend restarted while this backtest was running, so "
                        "it did not finish. Run it again."
                    ),
                }
                await redis_client.redis.set(key, await _redis_state_payload(state), ex=3600)
                cleared += 1
            except Exception:
                continue
    except Exception as e:
        logger.warning(f"[BACKTEST] Could not reconcile orphaned runs: {e}")

    if cleared:
        logger.info(f"[BACKTEST] Cleared {cleared} orphaned 'running' state(s) left by a previous process")
    return cleared


@router.get("/backtest_status")
async def get_backtest_status(current_user: User = Depends(get_current_user)):
    # 1. Try local memory first (instant)
    state = USER_BACKTEST_STATE.get(current_user.id)
    
    # 2. Fallback to Redis if missing (e.g. server restarted)
    if state is None and HAS_REDIS and redis_client and redis_client.redis:
        try:
            import asyncio

            import redis.exceptions
            data = await redis_client.redis.get(f"backtest_state:{current_user.id}")
            if data:
                state = json.loads(data)
                # Cache it back to memory
                USER_BACKTEST_STATE[current_user.id] = state
        except (Exception, asyncio.CancelledError, redis.exceptions.TimeoutError) as e:
            logger.warning(f"[API] Redis get status failed: {e}")
            
    if state is None:
        state = {"status": "idle", "progress": None}
        
    return {"status": state.get("status"), "progress": state.get("progress")}

@router.get("/latest_result")
async def get_backtest_latest_result(current_user: User = Depends(get_current_user)):
    state = USER_BACKTEST_STATE.get(current_user.id)
    
    if state is None and HAS_REDIS and redis_client and redis_client.redis:
        try:
            import asyncio

            import redis.exceptions
            data = await redis_client.redis.get(f"backtest_state:{current_user.id}")
            if data:
                state = json.loads(data)
                USER_BACKTEST_STATE[current_user.id] = state
        except (Exception, asyncio.CancelledError, redis.exceptions.TimeoutError) as e:
            logger.warning(f"[API] Redis get latest_result failed: {e}")
            
    if state and state.get("status") == "complete":
        # Lean view (see _lean_result_view), serialised in a worker thread and
        # returned as bytes, so FastAPI's jsonable_encoder never walks it on the
        # event loop; cached so a reload or reconnect costs nothing.
        import asyncio

        from fastapi.responses import Response
        src = state.get("result") or {}
        key = (src.get("backtest_id"), id(src))
        cached = _LATEST_RESULT_JSON.get(current_user.id)
        if cached is not None and cached[0] == key:
            body = cached[1]
        else:
            body = await asyncio.to_thread(_latest_result_json, src)
            _LATEST_RESULT_JSON[current_user.id] = (key, body)
        return Response(content=body, media_type="application/json")
    return {}

async def _completed_result(user_id):
    """The finished run for `user_id` (memory, then the Redis mirror), or None."""
    state = USER_BACKTEST_STATE.get(user_id)
    if state is None and HAS_REDIS and redis_client and redis_client.redis:
        try:
            data = await redis_client.redis.get(f"backtest_state:{user_id}")
            if data:
                state = json.loads(data)
                USER_BACKTEST_STATE[user_id] = state
        except Exception as e:
            logger.warning(f"[API] Redis get result failed: {e}")
    if state and state.get("status") == "complete":
        return state.get("result") or {}
    return None


@router.get("/latest_result/summary")
async def get_latest_result_summary(current_user: User = Depends(get_current_user)):
    """The finished run without its trade groups; they come from /latest_result/trades."""
    import asyncio

    from fastapi.responses import Response
    src = await _completed_result(current_user.id)
    if src is None:
        return {}
    t0 = _time_mod.perf_counter()
    body = await asyncio.to_thread(
        _cached, _SUMMARY_JSON, current_user.id, src,
        lambda: json.dumps(_summary_view(src), default=str).encode("utf-8"))
    logger.info(f"[BT-DELIVERY] summary {len(body) // 1024} KB in {(_time_mod.perf_counter() - t0) * 1000:.0f} ms")
    return Response(content=body, media_type="application/json")


@router.get("/latest_result/trades")
async def get_latest_result_trades(
    offset: int = 0,
    limit: int = 250,
    current_user: User = Depends(get_current_user),
):
    """One page of the finished run's trade groups, in run order. Built inline:
    a page is a bounded slice of slimmed groups (milliseconds), and must not
    queue behind whatever else holds the shared worker threads."""
    from fastapi.responses import Response
    src = await _completed_result(current_user.id)
    if src is None:
        raise HTTPException(status_code=404, detail="No completed backtest")
    t0 = _time_mod.perf_counter()
    body = _page_payload(src.get("grouped_trades") or [], offset, limit, src.get("backtest_id"), slim=_page_slim_one)
    logger.info(f"[BT-DELIVERY] trades offset={offset} {len(body) // 1024} KB "
                f"in {(_time_mod.perf_counter() - t0) * 1000:.0f} ms")
    return Response(content=body, media_type="application/json")


@router.post("/stop")
async def stop_backtest_endpoint(current_user: User = Depends(get_current_user)):
    state = USER_BACKTEST_STATE.get(current_user.id)
    
    if state is None and HAS_REDIS and redis_client and redis_client.redis:
        try:
            import asyncio

            import redis.exceptions
            data = await redis_client.redis.get(f"backtest_state:{current_user.id}")
            if data:
                state = json.loads(data)
        except (Exception, asyncio.CancelledError, redis.exceptions.TimeoutError) as e:
            logger.warning(f"[API] Redis get cancel failed: {e}")
        
    if state and state.get("status") == "running":
        state["status"] = "cancelled"
        USER_BACKTEST_STATE[current_user.id] = state
        if HAS_REDIS and redis_client and redis_client.redis:
            try:
                import asyncio

                import redis.exceptions
                await redis_client.redis.set(f"backtest_state:{current_user.id}", await _redis_state_payload(state), ex=3600)
            except (Exception, asyncio.CancelledError, redis.exceptions.TimeoutError) as e:
                logger.warning(f"[API] Redis set cancel failed: {e}")
        return {"message": "Backtest cancelled"}
    return {"message": "No running backtest found"}

@router.post("/backtest")
async def run_backtest_endpoint(
    req: BacktestRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Run a backtest in the background to prevent frontend timeouts.
    """
    state = await get_backtest_status(current_user)
    if _is_live_run(state):
        raise HTTPException(status_code=400, detail="A backtest is already running for this user.")
        
    from backend.services.bot_service import bot_service
    bot_service.log_system_event(f"Backtest queued: {req.symbol}", category="BACKTEST")

    # [Phase 13 section G] Tag every log record this run emits with a session id,
    # so "show me the logs from that run" is a query rather than a grep.
    log_session_id = log_hub.start_session(
        f"{req.symbol} / {req.strategy_id}", kind="backtest",
    )

    async def _run_backtest_task():
        global USER_BACKTEST_STATE
        initial_state = {
            "status": "running",
            "progress": {"stage": "Fetching data...", "pct": 0},
            "result": None
        }
        
        async def _save_state(state):
            # Memory is the source of truth and is updated synchronously, so a
            # slow or failing Redis can never make a finished run look unfinished.
            # `_time_mod` (module level), NOT `_time`: both task bodies import
            # `time as _time` further down, which makes `_time` a LOCAL of the
            # task for its whole body — so this closure read it before the
            # import had run and every backtest died here, after "queued" and
            # before "started".
            state["heartbeat"] = _time_mod.time()
            USER_BACKTEST_STATE[current_user.id] = state
            if HAS_REDIS and redis_client and redis_client.redis:
                try:
                    import asyncio

                    import redis.exceptions
                    # [T2.1] json.dumps of a finished run walks every trade's
                    # chart_data plus the replay series — hundreds of MB of pure
                    # Python work. Doing it inline blocked the event loop, so
                    # /backtest_status could not be served and the UI froze at
                    # whatever percentage was last written. Serialise in a
                    # thread, and strip the heavy payloads first.
                    payload = await asyncio.to_thread(
                        json.dumps, _redis_safe_state(state), default=str
                    )
                    await redis_client.redis.set(
                        f"backtest_state:{current_user.id}", payload, ex=3600
                    )
                except (Exception, asyncio.CancelledError, redis.exceptions.TimeoutError) as e:
                    logger.warning(f"[BACKTEST] Failed to save state to Redis: {e}")

        async def _get_state():
            # [T2.1] Memory FIRST, matching /backtest_status. This used to read
            # Redis first, so during the finalisation window the two disagreed:
            # if the last Redis SET failed (oversized payload / timeout) the
            # Redis copy stayed pinned at the old percentage for its full 3600s
            # TTL while memory already said "complete".
            cached = USER_BACKTEST_STATE.get(current_user.id)
            if cached is not None:
                return cached
            if HAS_REDIS and redis_client and redis_client.redis:
                try:
                    import asyncio

                    import redis.exceptions
                    data = await redis_client.redis.get(f"backtest_state:{current_user.id}")
                    if data:
                        return json.loads(data)
                except (Exception, asyncio.CancelledError, redis.exceptions.TimeoutError) as e:
                    logger.warning(f"[BACKTEST] Failed to get state from Redis: {e}")
            return initial_state.copy()

        await _save_state(initial_state)
        try:
            import time as _time

            from backend.api.websocket import manager as ws_manager
            from backend.backtester.runner import run_backtest
            from backend.mt5.data_fetcher import DataFetcher, DataFetchError
            from backend.services.bot_service import bot_service

            bt_start = _time.time()
            logger.info(f"═══ BACKTEST START ═══ {req.symbol} | user={current_user.email}")
            bot_service.log_system_event(f"Backtest started: {req.symbol}", category="BACKTEST")

            try:
                current_state = await _get_state()
                current_state["progress"] = {"stage": "Fetching historical data...", "pct": 5}
                await _save_state(current_state)
            except Exception as _e:
                logger.warning(f"[BACKTEST] Could not update progress state: {_e}")

            # A run that ends here must SAY so. These two paths used to
            # broadcast over the websocket and return, leaving the persisted
            # state at {"status": "running", "stage": "Fetching historical
            # data..."} for ever: the page showed a run that never finished
            # (indistinguishable from a slow one), and the next run was refused
            # because the endpoint sees a run already in progress.
            async def _fail(message: str):
                state = await _get_state()
                state["status"] = "error"
                state["progress"] = {"stage": "error", "message": message, "pct": 0}
                state["result"] = None
                await _save_state(state)
                try:
                    await ws_manager.broadcast_to_user(
                        current_user.id, {"type": "backtest_error", "message": message})
                except Exception as _ws_exc:
                    # The state is already saved, so a reload still shows the
                    # error. Logged because a silently dead socket is how "the
                    # page just sat there" becomes unexplainable.
                    logger.warning(f"[BACKTEST] could not push the error to the UI: {_ws_exc}")


            # NOTE: Engine is built first so we can call get_required_timeframes()
            # before deciding which data to fetch. Data fetch happens below.
            import pandas as pd

            from backend.core.config_schema import InstrumentSettings, UserConfigV2
            from backend.strategies.registry import get_strategy
            
            config = UserConfigV2()
            
            # Map risk fields
            config.risk.min_rr = req.min_rr
            config.risk.risk_per_trade_pct = req.risk_per_trade_pct
            config.risk.max_daily_drawdown_pct = req.max_daily_drawdown_pct
            config.risk.max_weekly_drawdown_pct = req.max_weekly_drawdown_pct
            config.risk.max_concurrent_positions = req.max_concurrent_positions
            config.risk.max_positions_per_symbol = req.max_positions_per_symbol
            config.risk.max_daily_trades = req.max_daily_trades
            
            # [parity] Start from what Settings has saved for this strategy, the
            # way bot_service builds a live engine. The slot's own parameters are
            # applied on top, below.
            seed_strategy_blocks(config, await load_saved_strategy_blocks(current_user.id))

            # Inject dynamic strategy parameters (see STRATEGY_PARAM_SECTION)
            _ignored = apply_strategy_params(config, req.strategy_id, req.strategy_params, req.symbol,
                                             use_measured_params=req.use_measured_params)
            if _ignored:
                logger.warning(
                    f"[BACKTEST] {req.strategy_id}: strategy_params keys ignored "
                    f"(not fields on the params dataclass): {_ignored}")
            if req.strategy_id == "VWAP_v1":
                # Sync VWAP's internal daily trade cap with the CB limit,
                # unless the user explicitly provided one in strategy_params.
                if "max_trades_per_day" not in req.strategy_params and req.max_daily_trades is not None:
                    config.vwap.max_trades_per_day = req.max_daily_trades
                        
            # [T2.7/T3.5] Session enablement is a strategy-level parameter, and the
            # ablation gave three different verdicts: remove it for HTFFVGFlip
            # (-0.170 contribution, actively harmful), loosen it for CRT (+0.009
            # while discarding 88.2% of candidates), keep it for VWAP (+0.064) and
            # BiasIFVG (+0.126). Applied here unless the request set it explicitly.
            try:
                from backend.strategies.strategy_defaults import get_strategy_defaults
                _sd = get_strategy_defaults(req.strategy_id)
                if "session_filter_enabled" in _sd and req.session_filter_enabled is None:
                    _target = {"VWAP_v1": "vwap"}.get(req.strategy_id)
                    _blk = getattr(config, _target, None) if _target else None
                    if _blk is not None and hasattr(_blk, "session_filter_enabled"):
                        _blk.session_filter_enabled = _sd["session_filter_enabled"]
                        logger.info(
                            f"[BACKTEST] {req.strategy_id}: session_filter_enabled="
                            f"{_sd['session_filter_enabled']} (measured strategy default)"
                        )
            except Exception as _e:
                logger.warning(f"[BACKTEST] strategy session default not applied: {_e}")

            # [per-slot] The request fields above are the account baseline; this
            # slot's own risk wins, and the strategy must be gated on the same
            # numbers the sizer will use.
            apply_resolved_risk_to_strategy_config(config, build_merged_risk_config(req))
            config.instrument_settings = [InstrumentSettings(symbol=req.symbol, strategy_id=req.strategy_id)]
            
            strategy_id = req.strategy_id
            if strategy_id == "SMC_v1":
                strategy_id = "VWAP_v1"
            engine_class = get_strategy(strategy_id)
            engine = engine_class(config)
            engine.is_backtesting = True
            # [B7] Record per-gate telemetry for backtests.
            #
            # `GateRecorder` defaults to enabled=False so live trading pays
            # nothing for it, and until now NOTHING on this route turned it on —
            # only `ablation.run_recording_pass` did, which the route cannot
            # reach. The consequence was that `rejection_funnel.strategy_rejections`
            # came back `{}` for every run ever saved, and every trade carried the
            # single lumped confluence tag `base_structure`. The 49 `self.gate(...)`
            # call sites across the engines recorded nothing.
            #
            # A backtest is offline and already CPU-bound, so the recorder's cost
            # is irrelevant here; `engine.py` picks the data up on completion.
            engine.gates.enabled = True

            # ── Dynamic timeframe dispatch ───────────────────────────────────────
            # Ask the engine which timeframes it actually needs instead of always
            # fetching H4 / M15 / M5. This ensures M5-only strategies (DriftJumpAlpha)
            # don't receive empty HTF slices that could trip minimum-bar guards.
            required_tfs = engine.get_required_timeframes()  # e.g. ["M5"] or ["H4","M15","M5"]
            logger.info(f"[BACKTEST] Strategy {req.strategy_id} requires timeframes: {required_tfs}")

            # ── Timeframe metadata used for data-fetch warmup & slice windows ──
            # [P1.8] `window` comes from strategies/windows.py, which the LIVE
            # scan loop also reads — the two used to be independent literals and
            # live handed strategies 5,000 M5 bars against this 500.
            from backend.strategies.windows import window_bars as _window_bars
            from backend.strategies.windows import WARMUP_BASE_DAYS
            TF_META = {
                "M1":  {"np_td": (1,  'm'), "warmup_days": WARMUP_BASE_DAYS["M1"],   "window": _window_bars("M1")},
                "M5":  {"np_td": (5,  'm'), "warmup_days": WARMUP_BASE_DAYS["M5"],   "window": _window_bars("M5")},
                "M15": {"np_td": (15, 'm'), "warmup_days": WARMUP_BASE_DAYS["M15"],  "window": _window_bars("M15")},
                "M30": {"np_td": (30, 'm'), "warmup_days": WARMUP_BASE_DAYS["M30"],  "window": _window_bars("M30")},
                "H1":  {"np_td": (1,  'h'), "warmup_days": WARMUP_BASE_DAYS["H1"],  "window": _window_bars("H1")},
                "H4":  {"np_td": (4,  'h'), "warmup_days": WARMUP_BASE_DAYS["H4"], "window": _window_bars("H4")},
                "D1":  {"np_td": (1,  'D'), "warmup_days": WARMUP_BASE_DAYS["D1"], "window": _window_bars("D1")},
            }

            # The fastest (primary clock) timeframe drives the simulation loop.
            # Sort TFs by their minute-equivalent so we pick the smallest.
            TF_MINUTES = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440}
            sorted_tfs = sorted(required_tfs, key=lambda t: TF_MINUTES.get(t, 999))
            primary_tf = sorted_tfs[0]  # fastest TF = clock driver

            # ── Fetch data for all required timeframes ───────────────────────────
            try:
                candles_by_tf: dict = {}
                if req.start_date and req.end_date:
                    start_dt = datetime.fromisoformat(req.start_date)
                    end_dt = datetime.fromisoformat(req.end_date)
                    from backend.strategies.windows import warmup_days as _warmup_days
                    for tf in required_tfs:
                        meta = TF_META.get(tf, TF_META["M5"])
                        tf_start = start_dt - pd.Timedelta(days=_warmup_days(tf, engine, meta["warmup_days"]))
                        candles_by_tf[tf] = await DataFetcher.get_data_range(req.symbol, tf, tf_start, end_dt)
                else:
                    for tf in required_tfs:
                        candles_by_tf[tf] = await DataFetcher.get_historical_data(req.symbol, tf, count=req.candle_count)
            except DataFetchError as e:
                bot_service.log_system_event(f"Backtest data fetch failed: {e.reason}", category="BACKTEST", level="ERROR")
                await _fail(str(e))
                return

            missing = [tf for tf, df in candles_by_tf.items() if df is None or df.empty]
            if missing:
                bot_service.log_system_event(f"Incomplete MTF data for backtest ({missing})", category="BACKTEST", level="ERROR")
                await _fail(f"No data for {missing} — the broker returned nothing for this symbol and date range.")
                return

            def _index_candles(df):
                if 'time' in df.columns:
                    return df.set_index(pd.to_datetime(df['time'], unit='s'))
                return df

            indexed_by_tf = {tf: _index_candles(df).sort_index() for tf, df in candles_by_tf.items()}

            # Convenience aliases for code below that still needs them (run_backtest call)
            candles_m15_idx = indexed_by_tf.get("M15", indexed_by_tf.get(primary_tf))
            candles_m5_idx  = indexed_by_tf.get("M5",  indexed_by_tf.get(primary_tf))

            signals = []

            # [Phase 13 section C.3] Replay stream. Announces one leg (this is
            # the single-symbol route) so the frontend can build its chart
            # before any bars arrive, then feeds it the Phase-1 bar walk.
            replay = ReplayStreamer(ws_manager, current_user.id, mode="single",
                                   enabled=True, stream=bool(getattr(req, "replay_enabled", True)))
            replay.init([{
                "slot_id": req.symbol,
                "symbol": req.symbol,
                "strategy_id": req.strategy_id,
                "timeframe": primary_tf,
            }])

            async def generate_signals_simulated():
                import asyncio
                import numpy as np
                import time

                sigs = []
                primary_sorted = indexed_by_tf[primary_tf]
                primary_times = primary_sorted.index.values

                # Prev-time trackers per TF to avoid calling on_bar for the same candle twice
                # The shared feeder (strategies/bar_feed.py) — the same bar sequence the live
                # scan loop hands its engines, so a backtest and live see identical calls.
                from backend.strategies.bar_feed import BarFeed
                _feed = BarFeed(engine, req.symbol, required_tfs)
                _feed.bind(indexed_by_tf)

                last_yield_time = time.monotonic()

                replay.leg_start(req.symbol, total_bars=max(0, len(primary_times) - 300))

                # ── Hoisted per-loop work ────────────────────────────────
                # Everything below used to be recomputed on EVERY bar. On a
                # 5,000-bar run that is thousands of redundant pandas/parse
                # operations, and they are what starved the event loop badly
                # enough to time the WebSocket out mid-run.
                #
                # OHLC as flat numpy arrays: `primary_sorted.iloc[i]` builds a
                # pandas Series per bar (~100us). Indexing a numpy array is ~1us.
                _rep_o = primary_sorted["open"].to_numpy(dtype=float)
                _rep_h = primary_sorted["high"].to_numpy(dtype=float)
                _rep_l = primary_sorted["low"].to_numpy(dtype=float)
                _rep_c = primary_sorted["close"].to_numpy(dtype=float)
                _rep_t = primary_times.astype("datetime64[s]").astype("int64")

                # Was `np.datetime64(datetime.fromisoformat(req.start_date))`
                # inside the loop — a date string parsed once per bar.
                _warmup_cutoff = (
                    np.datetime64(datetime.fromisoformat(req.start_date))
                    if req.start_date else None
                )
                # `sorted_tf.index.values` was also re-read per bar, per timeframe.
                _tf_times_by_tf = {tf: indexed_by_tf[tf].index.values for tf in required_tfs}

                for i in range(300, len(primary_times)):
                    # Yield on ELAPSED TIME, not bar count. `last_yield_time` was
                    # assigned here and never read — the time-based yield this
                    # implements was clearly intended and never written, so the
                    # loop yielded every 50 bars no matter how long those 50 bars
                    # took. With multi-timeframe pandas slicing per bar that is
                    # easily >1s of solid blocking, which is exactly long enough
                    # to drop the WebSocket and fail the health poll ("system
                    # goes offline"). Capping the block at ~40ms keeps the socket
                    # and the UI alive without adding a yield per bar.
                    _now = time.monotonic()
                    if (_now - last_yield_time) > 0.04:
                        await asyncio.sleep(0)
                        last_yield_time = time.monotonic()

                    if i % 600 == 0:
                        # [T2.1] Was `* 80 + 10`, which put signal generation at
                        # 10-90% and left the ENTIRE trade simulation crammed
                        # into the jump from 90 to 95 with no events at all —
                        # the "hangs at 95%" symptom. Signal generation is the
                        # cheaper half; give it 15-35 and let the simulation
                        # report across 35-90.
                        pct = int((i / len(primary_times)) * 20) + 15
                        current_state = await _get_state()
                        if current_state.get("status") == "cancelled":
                            bot_service.log_system_event("Backtest cancelled by user", category="BACKTEST")
                            raise Exception("Backtest Cancelled")
                        current_state["progress"] = {"stage": "Running simulation...", "pct": pct}
                        await _save_state(current_state)
                        try:
                            asyncio.create_task(ws_manager.broadcast_to_user(current_user.id, {
                                "type": "backtest_progress", "stage": "Running simulation...", "pct": pct
                            }))
                        except: pass

                    current_time = primary_times[i]
                    is_warmup = _warmup_cutoff is not None and current_time < _warmup_cutoff

                    # Stream the bar being processed. Warm-up bars are skipped:
                    # they exist only to prime indicator state and are outside
                    # the window the user asked to see.
                    if not is_warmup:
                        replay.bar(req.symbol, {
                            "time": int(_rep_t[i]),
                            "open": float(_rep_o[i]),
                            "high": float(_rep_h[i]),
                            "low": float(_rep_l[i]),
                            "close": float(_rep_c[i]),
                        })

                    sig = await _feed.step(i)

                    if sig and not is_warmup:
                        # [P6.1] Stamp the signal with the bar that PRODUCED it, not with
                        # `current_time`. The engine fills a signal on the first bar whose
                        # open is strictly after `sig["time"]` (engine.py's lookahead
                        # guard), and the slice handed to on_bar above ends at bar i-1 —
                        # so stamping bar i's open made every entry fill at bar i+1, one
                        # whole bar later than live, which fills at the first price after
                        # bar i-1 closes (= bar i's open). Measured on ORB_v1/GBPJPY over
                        # the last 8 months: all 152 entries were one M15 bar late and the
                        # run booked +21.7R against +32.0R for the same setups filled at
                        # live's price (tick-replay confirms +0.18R/trade).
                        _signal_bar_time = int(_rep_t[i - 1])
                        sig_dict = {
                            "symbol": sig.symbol,
                            "direction": sig.direction,
                            "time": _signal_bar_time,
                            "entry_price": sig.entry_price,
                            "stop_loss": sig.stop_loss,
                            "take_profit": sig.take_profit,
                            "timeframe": sig.timeframe,  # [12.10] see risk/engine.py's note
                            "confluence_score": sig.confluence_score,
                            "score_breakdown": sig.metadata.get("score_breakdown", {}),
                            "metadata": sig.metadata,
                            # Carry confirmations list so engine.py's _create_position()
                            # populates the Entry Confirmations panel in the frontend.
                            "confirmations": sig.metadata.get("confirmations", []),
                        }
                        sigs.append(sig_dict)
                        replay.signal(req.symbol, sig_dict)

                        # Runaway guard. A strategy that re-detects the same setup
                        # every bar can emit tens of thousands of signals, and the
                        # cost is not just a bad result: the log grows without
                        # bound, memory climbs, and the event loop starves until
                        # the whole backend stops answering — which is what
                        # "backtest never finishes / bot goes offline" actually was.
                        #
                        # 5,000 is far above any legitimate run (the widest real
                        # one so far produced 77 on 17k bars), so hitting this
                        # means something is wrong, and stopping with a partial
                        # result plus a loud log beats hanging the process.
                        if len(sigs) >= MAX_SIGNALS_PER_RUN:
                            logger.error(
                                f"[BACKTEST] {req.symbol}: signal cap {MAX_SIGNALS_PER_RUN} hit at "
                                f"bar {i}/{len(primary_times)} — aborting signal generation. "
                                f"This almost always means a setup is re-arming every bar rather "
                                f"than once. Check the run log for a repeated neckline/zone."
                            )
                            bot_service.log_system_event(
                                f"Backtest {req.symbol}: signal cap hit ({MAX_SIGNALS_PER_RUN}) — "
                                f"stopped early to protect the server.",
                                category="BACKTEST", level="ERROR",
                            )
                            break

                replay.leg_done(req.symbol)
                return sigs

            signals = await generate_signals_simulated()
            candles = indexed_by_tf.get("M5", indexed_by_tf[primary_tf])

            merged_risk_config = build_merged_risk_config(req)
            # Settings supplies anything the request left unset (the stop-fill
            # model above all), so a toggle on the Defaults page changes a run.
            apply_saved_sim_settings(merged_risk_config, await load_saved_risk(current_user.id))

            current_state = await _get_state()
            # [T2.1] The simulation reports its own progress across 35-90 via
            # this callback. Previously the bar jumped straight to 95 here and
            # then sat there for the whole simulation with nothing emitted.
            #
            # [B4] `run_backtest` hands the engine to `asyncio.to_thread`, so
            # this callback runs on a WORKER THREAD. `asyncio.create_task()`
            # requires a running loop in the calling thread and raises
            # `RuntimeError: no running event loop` there — which the old bare
            # `except Exception: pass` swallowed, so not one progress frame was
            # ever broadcast during a simulation. The bar sat at 35 until the
            # thread returned and then jumped to 100.
            #
            # Capture the loop here (we are still on it) and hand work back to
            # it with `run_coroutine_threadsafe`, which is the thread-safe entry
            # point. Failures are logged rather than silently dropped.
            # [18.4] Simulation progress via a real BacktestProgress phase.
            #
            # A plain callback cannot work here: runner.run_backtest tests
            # `progress_phase is None` to decide whether it owns the progress
            # scale, and calls `.set()` on it. Passing a bare function raised
            # NameError and killed every run.
            #
            # `_owned_scale` is also what stops run_backtest broadcasting
            # stage="complete" before this route has assembled the result —
            # the actual cause of "results only appear after a refresh".
            from backend.services.backtest_progress import BacktestProgress

            _progress = BacktestProgress(
                user_id=current_user.id,
                broadcast=lambda uid, payload: ws_manager.broadcast_to_user(uid, payload),
                save_state=lambda payload: _save_state(
                    {**USER_BACKTEST_STATE.get(current_user.id, {}), "progress": payload}
                ),
            )
            PH_SIM = _progress.phase(35, 90, "Simulating trades...")
            # `.note` is a pure assignment inside the worker thread; this task
            # does the actual I/O on the event loop.
            _pump_task = asyncio.create_task(_progress.pump())

            current_state["progress"] = {"stage": "Simulating trades...", "pct": 35}
            await _save_state(current_state)
            candles_m1 = await _intrabar_minutes(req, primary_tf, merged_risk_config, candles)
            results = await run_backtest(
                user_id=current_user.id,
                strategy_id=req.strategy_id,
                symbol=req.symbol,
                candles=candles,
                signals=signals,
                risk_config=merged_risk_config,
                initial_balance=req.initial_balance,
                candles_m15=candles_m15_idx,
                candles_m5=candles_m5_idx,
                save_mode="DISCARD",
                strategy=engine,  # [Phase 14 B2.3] enables on_position_bar hook
                progress_phase=PH_SIM,
                # [B6] H1 context for the trade viewer's higher-timeframe pane.
                candles_h1=indexed_by_tf.get("H1"),
                candles_m1=candles_m1,
            )

            # [4.9] The supervised half, from the SAME signals and the same
            # frame. The run above is the unsupervised baseline; this one adds
            # the agents and nothing else, so the difference between the two is
            # the supervisor's effect rather than two runs that drifted apart.
            supervision = None
            if req.supervising_agents:
                supervision = await _run_supervised(
                    req, candles, signals, merged_risk_config, engine,
                    candles_m15_idx, candles_m5_idx, indexed_by_tf.get("H1"),
                    current_user.id, results)

            # [18.4] Stop the pump as soon as the engine returns. Leaving it
            # running would keep polling for the life of the request, and
            # `close()` before the route emits its own stage="complete" is what
            # guarantees nothing else claims the run is finished first.
            _progress.close()
            _pump_task.cancel()

            if supervision is not None:
                results["supervision"] = supervision
            report = results.get("report")
            elapsed = (_time.time() - bt_start) * 1000
            pnl = results.get('final_balance', 0) - req.initial_balance
            wr = (report.win_rate if report else 0) * 100
            bot_service.log_system_event(
                f"Backtest complete: {req.symbol} | {results['total_trades']} trades | P&L=${pnl:.2f} | WR={wr:.1f}%",
                category="BACKTEST"
            )

            import numpy as _np

            def _sanitize(obj):
                import math
                if isinstance(obj, dict):
                    return {k: _sanitize(v) for k, v in obj.items()}
                elif isinstance(obj, (list, tuple)):
                    return [_sanitize(v) for v in obj]
                elif isinstance(obj, (_np.bool_, bool)):
                    return bool(obj)
                elif isinstance(obj, (_np.integer, int)):
                    return int(obj)
                elif isinstance(obj, (_np.floating, float)):
                    if math.isnan(obj) or math.isinf(obj):
                        return None
                    return float(obj)
                elif isinstance(obj, _np.ndarray):
                    return _sanitize(obj.tolist())
                elif isinstance(obj, (int, float)) and pd.isna(obj):
                    return None
                elif isinstance(obj, pd.Timestamp) or hasattr(obj, 'isoformat'):
                    return obj.isoformat()
                elif isinstance(obj, (str, type(None))):
                    return obj
                return str(obj)

            response = {
                "backtest_id": results["backtest_id"],
                "initial_balance": results["initial_balance"],
                "final_balance": results["final_balance"],
                "total_trades": results["total_trades"],
                "total_signals": results.get("total_signals", 0),
                "invalid_signals": results.get("invalid_signals", 0),
                "equity_curve": results.get("equity_curve", []),
                "trades": results.get("trades", []),
                "grouped_trades": results.get("grouped_trades", []),
                "run_logs": _filter_run_logs(getattr(engine, 'run_logs', [])),
                # [I1] The funnel is computed by the engine (self.rejection_funnel)
                # and was silently dropped here — the frontend's rejection-funnel
                # panel (Backtester.jsx) has never had data to render for a
                # single-symbol run. The portfolio route already includes this key;
                # this brings the single-symbol route to parity with it.
                "rejection_funnel": results.get("rejection_funnel", {}),
                # [I4] Every signal the strategy emitted that did NOT become a trade,
                # with the gate that stopped it — answers "was there a setup that day"
                # without re-running. Capped upstream in the engine at 500.
                "blocked_signals": results.get("blocked_signals", []),
                # [2.24] Distinguishes a drawdown-latched stretch from "no setups".
                "circuit_breaker_summary": results.get("circuit_breaker_summary", {}),
                # params_snapshot records the REQUEST as submitted. Merge in the
                # cost model the engine actually resolved, so a saved backtest
                # records what costs it assumed and where each came from
                # (USER vs MT5 vs ASSET_CLASS_DEFAULT) — otherwise an "auto"/None
                # request is unreproducible after the fact.
                "params_snapshot": {
                    **(req.model_dump() if hasattr(req, "model_dump") else req.dict()),
                    "resolved_cost_model": results.get("cost_model", {}),
                },
                "cost_model": results.get("cost_model", {}),
                # [P1.2] What the stop-fill model actually charged this run.
                "fill_model": results.get("fill_model", {}),
                # [P5.9/P5.10] The overlap-aware verdict — read this before
                # profit_factor, which treats overlapping trades as independent.
                "significance": results.get("significance", {}),
                "log_session_id": log_session_id,
                "report": {
                    "win_rate": report.win_rate if report else 0,
                    "profit_factor": report.profit_factor if report else 0,
                    "sharpe_ratio": report.sharpe_ratio if report else 0,
                    "sortino_ratio": report.sortino_ratio if report else 0,
                    "max_drawdown_pct": report.max_drawdown_pct if report else 0,
                    "max_drawdown_pct_of_peak": getattr(report, "max_drawdown_pct_of_peak", 0) if report else 0,
                    "total_pnl": report.total_pnl if report else 0,
                    "expectancy_r": report.expectancy_r if report else 0,
                    "tp1_hit_rate": report.tp1_hit_rate if report else 0,
                    "tp2_hit_rate": report.tp2_hit_rate if report else 0,
                    "tp3_hit_rate": report.tp3_hit_rate if report else 0,
                    "tp4_hit_rate": report.tp4_hit_rate if report else 0,
                    "tp5_hit_rate": report.tp5_hit_rate if report else 0,
                    "sl_hit_rate": report.sl_hit_rate if report else 0,
                    "trail_hit_rate": report.trail_hit_rate if report else 0,
                    "be_hit_rate": report.be_hit_rate if report else 0,
                    "london_win_rate": report.london_win_rate if report else 0,
                    "ny_win_rate": report.ny_win_rate if report else 0,
                    "overlap_win_rate": report.overlap_win_rate if report else 0,
                    "max_consecutive_wins": report.max_consecutive_wins if report else 0,
                    "max_consecutive_losses": report.max_consecutive_losses if report else 0,
                    "bias_stats": report.bias_stats if report and hasattr(report, "bias_stats") else {},
                    "confluence_stats": report.confluence_stats if report and hasattr(report, "confluence_stats") else {},
                },
            }
            
            # [Phase 13 section C.7] The continuous per-leg bar series, so the
            # finished run can be scrubbed end-to-end. Distinct from each
            # trade's own chart_data, which is only a +/-30-bar slice capped at
            # 500 bars and cannot show the run as a whole.
            try:
                response["replay"] = replay.series_payload()
                replay.done()
                logger.info(f"[replay] single run complete: {replay.stats}")
            except Exception as e:
                logger.warning(f"[replay] series attach failed (chart only, run unaffected): {e}")

            # [T2.1] _sanitize recursively walks every bar of every trade's
            # chart_data, chart_data_m15, chart_data_m5 and smc_data plus the
            # replay series. On a large run that is tens of millions of Python
            # objects — seconds to minutes of solid CPU. Run it in a thread so
            # the event loop keeps answering /backtest_status.
            # Post-sim timing. The run reports 90% at the end of the simulation
            # phase (PH_SIM), so anything slow AFTER this point looks to the user
            # like "stuck at 90%" with no indication of which step is running.
            # These three lines turn that into a log you can read.
            _t0 = _time.perf_counter()
            sanitized = await asyncio.to_thread(_sanitize, response)
            logger.info(f"[BT-TIMING] _sanitize took {_time.perf_counter() - _t0:.1f}s")
            # The engine output is copied into `sanitized`; drop the originals so a
            # big run does not hold two copies of itself.
            results = None
            response = None

            current_state = await _get_state()
            current_state["status"] = "complete"
            current_state["progress"] = {"stage": "complete", "pct": 100}
            current_state["result"] = sanitized
            
            # Save first, then announce. The page fetches the run from
            # /latest_result when it hears "complete"; announcing before the save
            # let that fetch race the state write and come back empty. The
            # announcement carries only the headline — the finished run pushed
            # through one WebSocket frame froze the tab or dropped the socket on
            # large runs (see _lean_result_view).
            _t2 = _time.perf_counter()
            await _save_state(current_state)
            logger.info(f"[BT-TIMING] _save_state took {_time.perf_counter() - _t2:.1f}s")
            await ws_manager.broadcast_to_user(current_user.id, _completion_envelope(sanitized))

            # Why the signals that did not trade did not trade. Sent AFTER the
            # save and the announcement, and inside its own guard, so a
            # reporting failure cannot cost the user a finished run.
            try:
                from backend.services import rejection_report as _rr
                _f = (sanitized or {}).get("rejection_funnel") or {}
                _t = _rr.totals(_f)
                await _rr.notify(
                    _f,
                    title=(f"Backtest finished - {_t['approved']:,} of "
                           f"{_t['raised']:,} signals taken"),
                    # No `timeframe` field exists on BacktestRequest, and
                    # reaching for one raised INSIDE this guard - which swallowed
                    # the error and meant the report never sent at all.
                    subtitle=f"{req.symbol} - {req.strategy_id}")
            except Exception as _exc:                       # noqa: BLE001
                logger.warning(f"[BT] rejection report not sent: {_exc}")

        except Exception as e:
            current_state = await _get_state()
            current_state["status"] = "error"
            current_state["progress"] = {"stage": "error", "message": str(e), "pct": 0}
            current_state["result"] = None
            
            try:
                await ws_manager.broadcast_to_user(current_user.id, {"type": "backtest_error", "message": str(e)})
            except: pass

            await _save_state(current_state)
            
            import traceback
            logger.error(f"Backtest error: {e}\n{traceback.format_exc()}")
            from backend.api.websocket import manager as ws_manager
            from backend.services.bot_service import bot_service
            bot_service.log_system_event(f"Backtest failed: {e!s}", category="BACKTEST", level="ERROR")
            try:
                await ws_manager.broadcast_to_user(current_user.id, {"type": "backtest_error", "message": str(e)})
            except: pass
        finally:
            log_hub.end_session(log_session_id)

    background_tasks.add_task(_run_backtest_task)
    return {"status": "started", "message": "Backtest queued and running in the background.", "log_session_id": log_session_id}


@router.post("/portfolio_backtest")
async def run_portfolio_backtest_endpoint(
    req: PortfolioBacktestRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
):
    """
    Run a portfolio (multi-symbol, multi-strategy) backtest in the background.
    All symbols share the same global risk parameters, tracked on a single timeline.
    """
    state = await get_backtest_status(current_user)
    if _is_live_run(state):
        raise HTTPException(status_code=400, detail="A backtest is already running for this user.")
        
    from backend.services.bot_service import bot_service
    sym_list = [s.symbol for s in req.symbols]
    bot_service.log_system_event(f"Portfolio backtest queued: {', '.join(sym_list)}", category="BACKTEST")

    # [Phase 13 section G] See the single-symbol route — same reasoning.
    log_session_id = log_hub.start_session(
        f"Portfolio: {', '.join(sym_list[:4])}{'...' if len(sym_list) > 4 else ''}",
        kind="portfolio_backtest",
    )

    async def _run_portfolio_task():
        global USER_BACKTEST_STATE
        initial_state = {"status": "running", "progress": {"stage": "Fetching data...", "pct": 0}, "result": None}

        async def _save_state(state):
            # `_time_mod` (module level), NOT `_time`: both task bodies import
            # `time as _time` further down, which makes `_time` a LOCAL of the
            # task for its whole body — so this closure read it before the
            # import had run and every backtest died here, after "queued" and
            # before "started".
            state["heartbeat"] = _time_mod.time()
            USER_BACKTEST_STATE[current_user.id] = state
            if HAS_REDIS and redis_client and redis_client.redis:
                try:
                    import redis.exceptions
                    await redis_client.redis.set(f"backtest_state:{current_user.id}", await _redis_state_payload(state), ex=3600)
                except Exception as e:
                    logger.warning(f"[PORTFOLIO_BT] Redis save failed: {e}")

        async def _get_state():
            if HAS_REDIS and redis_client and redis_client.redis:
                try:
                    import redis.exceptions
                    data = await redis_client.redis.get(f"backtest_state:{current_user.id}")
                    if data:
                        return json.loads(data)
                except Exception as _redis_exc:
                    logger.debug(
                        f"[BACKTEST] Redis state read failed, using the in-process copy: "
                        f"{_redis_exc}")
            return USER_BACKTEST_STATE.get(current_user.id, initial_state.copy())

        await _save_state(initial_state)
        try:
            import asyncio
            import time as _time
            import pandas as pd

            from backend.api.websocket import manager as ws_manager
            from backend.backtester.portfolio_engine import PortfolioBacktestEngine
            from backend.core.config_schema import InstrumentSettings, UserConfigV2
            from backend.mt5.data_fetcher import DataFetcher, DataFetchError
            from backend.strategies.registry import get_strategy
            from backend.services.bot_service import bot_service

            bt_start = _time.time()
            logger.info(f"═══ PORTFOLIO BACKTEST START ═══ {sym_list} | user={current_user.email}")

            # [P1.8] `window` comes from strategies/windows.py, which the LIVE
            # scan loop also reads — the two used to be independent literals and
            # live handed strategies 5,000 M5 bars against this 500.
            from backend.strategies.windows import window_bars as _window_bars
            from backend.strategies.windows import WARMUP_BASE_DAYS
            TF_META = {
                "M1":  {"np_td": (1,  'm'), "warmup_days": WARMUP_BASE_DAYS["M1"],   "window": _window_bars("M1")},
                "M5":  {"np_td": (5,  'm'), "warmup_days": WARMUP_BASE_DAYS["M5"],   "window": _window_bars("M5")},
                "M15": {"np_td": (15, 'm'), "warmup_days": WARMUP_BASE_DAYS["M15"],  "window": _window_bars("M15")},
                "M30": {"np_td": (30, 'm'), "warmup_days": WARMUP_BASE_DAYS["M30"],  "window": _window_bars("M30")},
                "H1":  {"np_td": (1,  'h'), "warmup_days": WARMUP_BASE_DAYS["H1"],  "window": _window_bars("H1")},
                "H4":  {"np_td": (4,  'h'), "warmup_days": WARMUP_BASE_DAYS["H4"], "window": _window_bars("H4")},
                "D1":  {"np_td": (1,  'D'), "warmup_days": WARMUP_BASE_DAYS["D1"], "window": _window_bars("D1")},
            }
            TF_MINUTES = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440}

            # Build shared risk config
            merged_risk_config = {

                "risk_per_trade_pct": req.risk_per_trade_pct,
                "min_rr": req.min_rr,
                "tp_count": req.tp_count,
                "tp1_rr": req.tp1_rr, "tp2_rr": req.tp2_rr, "tp3_rr": req.tp3_rr,
                "tp4_rr": req.tp4_rr, "tp5_rr": req.tp5_rr,
                "tp_splits": req.tp_splits,
                "be_trigger_rr": req.be_trigger_rr,
                "be_buffer_pips": req.be_buffer_pips,
                "trail_method_tp2": req.trail_method_tp2, "trail_method_tp3": req.trail_method_tp3,
                "trail_method_tp4": req.trail_method_tp4, "trail_method_tp5": req.trail_method_tp5,
                "atr_trail_multiplier": req.atr_trail_multiplier,
                "trail_pips": req.trail_pips,
                "session_filter_enabled": req.session_filter_enabled,
                "multi_position_mode": req.tp_count > 1,
                "max_daily_drawdown_pct": req.max_daily_drawdown_pct,
                "max_weekly_drawdown_pct": req.max_weekly_drawdown_pct,
                "max_concurrent_positions": req.max_concurrent_positions,
                "max_positions_per_symbol": req.max_positions_per_symbol,
                "max_daily_trades": req.max_daily_trades,
                "target_profit_enabled": req.target_profit_enabled,
                "max_daily_profit": req.max_daily_profit,
                "max_weekly_profit": req.max_weekly_profit,
                "prop_firm": req.prop_firm,
                "max_risk_hard_cap_pct": req.max_risk_hard_cap_pct,
                # Simulation costs and wick simulation.
                # None -> engine sources the value from broker data
                # (live MT5 -> asset-class default). Explicit numbers still win.
                "slippage_pips": req.slippage_pips,
                "commission_per_lot": req.commission_per_lot,
                "spread_pips": req.spread_pips,
                "swap_long_per_lot_per_day": req.swap_long_per_lot_per_day,
                "swap_short_per_lot_per_day": req.swap_short_per_lot_per_day,
                "stops_level_pips": req.stops_level_pips,
                "simulate_wicks": req.simulate_wicks,
                "stop_fill_model": req.stop_fill_model,
                "stop_fill_seed": req.stop_fill_seed,
                "vol_target_annual_pct": req.vol_target_annual_pct,
                "vol_target_lookback_bars": req.vol_target_lookback_bars,
                "vol_target_min_scale": req.vol_target_min_scale,
                "vol_target_max_scale": req.vol_target_max_scale,
                # [2.15] Per-strategy TP1 RR override — see DriftJumpAlphaParams.tp1_rr_override.
                "tp1_rr_overrides_by_strategy": {
                    sym_cfg.strategy_id: sym_cfg.strategy_params["tp1_rr_override"]
                    for sym_cfg in req.symbols
                    if sym_cfg.strategy_params.get("tp1_rr_override") is not None
                },
                # [17.1] Per-ROW (symbol+strategy) R:R and TP count. More
                # specific than the per-strategy map above and takes priority,
                # so one portfolio run can hold several different targets.
                # [18.3] Measured defaults, overridden per row where the UI
                # set one. A row left blank inherits the measured value.
                "tp1_rr_overrides_by_slot": {
                    **get_slot_tp1_rr_defaults(),
                    **{f"{sym_cfg.symbol.upper()}|{sym_cfg.strategy_id}": sym_cfg.tp1_rr
                       for sym_cfg in req.symbols if sym_cfg.tp1_rr is not None},
                },
                "tp_count_overrides_by_slot": {
                    f"{sym_cfg.symbol.upper()}|{sym_cfg.strategy_id}": sym_cfg.tp_count
                    for sym_cfg in req.symbols if sym_cfg.tp_count is not None
                },
                # [Phase 2 sizing-truth] only merged when explicitly set — None
                # left out so risk/engine.py's own default resolution applies.
                **{
                    k: v for k, v in {
                        "max_margin_utilisation_pct": req.max_margin_utilisation_pct,
                        "min_deployable_risk_pct": req.min_deployable_risk_pct,
                        "min_stop_spread_multiple": req.min_stop_spread_multiple,
                        "confluence_risk_tiers": req.confluence_risk_tiers,
                        "reject_below_confluence": req.reject_below_confluence,
                        "post_split_risk_tolerance_pct": req.post_split_risk_tolerance_pct,
                        "exit_slippage_pips": req.exit_slippage_pips,
                        "open_risk_weight": req.open_risk_weight,
                        "allow_pyramiding": req.allow_pyramiding,
                        "min_bars_between_entries": req.min_bars_between_entries,
                        "max_account_leverage": req.max_account_leverage,
                        "min_sl_pips": req.min_sl_pips,
                        "sizing_basis": req.sizing_basis,
                        "be_spread_multiple": req.be_spread_multiple,
                        "trail_require_be_first": req.trail_require_be_first,
                        "be_mode": req.be_mode,
                        "be_trigger_tp_level": req.be_trigger_tp_level,
                        "trail_method_tp1": req.trail_method_tp1,
                        "trail_mode": req.trail_mode,
                        "trail_trigger_rr": req.trail_trigger_rr,
                        "trail_trigger_tp_level": req.trail_trigger_tp_level,
                        "tp_volume_pcts": req.tp_volume_pcts,
                        "max_cluster_risk_pct": req.max_cluster_risk_pct,
                        "max_net_direction_risk_pct": req.max_net_direction_risk_pct,
                        "symbol_cluster_overrides": req.symbol_cluster_overrides,
                        "strategy_risk_budget_pct": req.strategy_risk_budget_pct,
                    }.items() if v is not None
                },
                **(req.risk_config or {}),
            }

            # Per-strategy measured exits, applied per ROW. Live builds its risk
            # config per signal and lays each strategy's defaults on it
            # (bot_service); a basket used to run ONE exit ladder for every leg,
            # so ORB (measured: 1 TP, no break-even) ran with three TP legs and
            # break-even beside APA. Row-level tp1_rr / tp_count still win.
            portfolio_exit_overrides: dict[str, dict] = {}
            from backend.risk.slot_book import resolve_slot_risk_config
            from backend.strategies.strategy_defaults import measured_min_rr_by_strategy
            merged_risk_config["min_rr_by_strategy"] = measured_min_rr_by_strategy(
                {c.strategy_id for c in req.symbols})
            if req.use_strategy_exit_defaults:
                from backend.strategies.strategy_defaults import OVERRIDABLE, get_strategy_defaults
                for sym_cfg in req.symbols:
                    _sd = get_strategy_defaults(sym_cfg.strategy_id)
                    if not _sd:
                        continue
                    _row = f"{sym_cfg.symbol.upper()}|{sym_cfg.strategy_id}"
                    if "tp1_rr" in _sd and sym_cfg.tp1_rr is None:
                        merged_risk_config["tp1_rr_overrides_by_slot"].setdefault(_row, _sd["tp1_rr"])
                    if "tp_count" in _sd and sym_cfg.tp_count is None:
                        merged_risk_config["tp_count_overrides_by_slot"].setdefault(_row, _sd["tp_count"])
                    _ex = {k: v for k, v in _sd.items()
                           if k in OVERRIDABLE and k not in ("tp1_rr", "tp_count")}
                    if _ex:
                        portfolio_exit_overrides[sym_cfg.strategy_id] = _ex

            # ── Fetch data & generate signals per symbol ──
            portfolio_data = {}
            portfolio_data_m15 = {}
            portfolio_data_m5 = {}
            portfolio_signals = {}
            portfolio_strategies = {}  # slot_key -> engine, for strategy-owned exits
            # [12.8/Part14] cache_key (usually slot_id) -> real symbol, passed
            # to PortfolioBacktestEngine.run() so it can resolve costs/pip-size
            # against the real symbol while keying its internal per-slot dicts
            # by cache_key — this is what lets two rows share `symbol` under
            # different strategies without colliding.
            symbol_map: dict[str, str] = {}
            # [per-slot] slot key -> that slot's resolved risk config.
            portfolio_slot_configs: dict[str, dict] = {}
            portfolio_run_logs = []  # Aggregated across all per-symbol strategy engines
            total_symbols = len(req.symbols)

            # [Phase 13 section C.5] Replay stream. One leg per SLOT, not per
            # symbol: Phase 12 allows the same symbol under two strategies, and
            # keying tabs by symbol alone would merge two independent legs into
            # one chart — the exact aliasing the "independent legs" principle
            # forbids. Announced up front so every tab exists before the first
            # bar arrives, and the tab strip doesn't reflow mid-run.
            replay = ReplayStreamer(ws_manager, current_user.id, mode="portfolio",
                                   enabled=True, stream=bool(getattr(req, "replay_enabled", True)))
            replay.init([
                {
                    "slot_id": c.slot_id or f"{c.symbol}::{c.strategy_id}",
                    "symbol": c.symbol,
                    "strategy_id": c.strategy_id,
                    "timeframe": None,  # filled in by replay_leg_start
                }
                for c in req.symbols
            ])

            # [parity] Read once: every row starts from what Settings has saved
            # for its strategy, the way bot_service builds a live engine.
            _saved_strategy_blocks = await load_saved_strategy_blocks(current_user.id)
            apply_saved_sim_settings(merged_risk_config, await load_saved_risk(current_user.id))

            for sym_idx, sym_cfg in enumerate(req.symbols):
                sym = sym_cfg.symbol
                strat_id = sym_cfg.strategy_id
                # [12.8] Falls back to a deterministic symbol+strategy composite
                # when the caller doesn't supply slot_id — still collision-free
                # for the common "same symbol, different strategy" case.
                slot_key = sym_cfg.slot_id or f"{sym}::{strat_id}"
                symbol_map[slot_key] = sym
                # [per-slot] The config THIS row trades under. Resolved by the
                # same function live and the single-symbol path use, so one slot
                # means one thing everywhere.
                _row_over = dict(sym_cfg.risk or {})
                if sym_cfg.tp1_rr is not None:
                    _row_over["tp1_rr"] = sym_cfg.tp1_rr
                if sym_cfg.tp_count is not None:
                    _row_over["tp_count"] = sym_cfg.tp_count
                portfolio_slot_configs[slot_key] = resolve_slot_risk_config(
                    merged_risk_config, strat_id, overrides=_row_over,
                    use_strategy_exit_defaults=req.use_strategy_exit_defaults,
                )

                pct_base = int((sym_idx / total_symbols) * 80)
                current_state = await _get_state()
                current_state["progress"] = {"stage": f"Fetching {sym} ({sym_idx + 1}/{total_symbols})...", "pct": pct_base}
                await _save_state(current_state)
                await ws_manager.broadcast_to_user(current_user.id, {"type": "backtest_progress", **current_state["progress"]})

                # Check for cancellation
                if current_state.get("status") == "cancelled":
                    raise Exception("Portfolio Backtest Cancelled")

                # Build strategy config for this symbol
                config = UserConfigV2()
                config.risk.min_rr = req.min_rr
                config.risk.risk_per_trade_pct = req.risk_per_trade_pct
                # [per-slot] ...then THIS row's resolved risk, so a row that
                # overrides risk is not gated on the page's value.
                apply_resolved_risk_to_strategy_config(config, portfolio_slot_configs[slot_key])
                # [parity] as above: the saved block is the base for every row.
                seed_strategy_blocks(config, _saved_strategy_blocks)
                _ign = apply_strategy_params(config, strat_id, sym_cfg.strategy_params, sym_cfg.symbol,
                                             use_measured_params=sym_cfg.use_measured_params)
                if _ign:
                    logger.warning(
                        f"[PORTFOLIO] {sym}/{strat_id}: strategy_params keys "
                        f"ignored: {_ign}")
                # Sync VWAP's internal daily trade cap with the CB limit,
                # unless the user explicitly provided one in strategy_params.
                if strat_id == "VWAP_v1" and "max_trades_per_day" not in sym_cfg.strategy_params:
                    config.vwap.max_trades_per_day = req.max_daily_trades

                config.instrument_settings = [InstrumentSettings(symbol=sym, strategy_id=strat_id)]
                if strat_id == "SMC_v1":
                    strat_id = "VWAP_v1"
                engine_class = get_strategy(strat_id)
                strategy_engine = engine_class(config)
                strategy_engine.is_backtesting = True
                strategy_engine.gates.enabled = True  # [B7] see the single-symbol path

                required_tfs = strategy_engine.get_required_timeframes()
                sorted_tfs = sorted(required_tfs, key=lambda t: TF_MINUTES.get(t, 999))
                primary_tf = sorted_tfs[0]

                # Fetch data
                candles_by_tf = {}
                try:
                    if req.start_date and req.end_date:
                        start_dt = datetime.fromisoformat(req.start_date)
                        end_dt = datetime.fromisoformat(req.end_date)
                        from backend.strategies.windows import warmup_days as _warmup_days
                        for tf in required_tfs:
                            meta = TF_META.get(tf, TF_META["M5"])
                            tf_start = start_dt - pd.Timedelta(days=_warmup_days(tf, strategy_engine, meta["warmup_days"]))
                            candles_by_tf[tf] = await DataFetcher.get_data_range(sym, tf, tf_start, end_dt)
                    else:
                        for tf in required_tfs:
                            candles_by_tf[tf] = await DataFetcher.get_historical_data(sym, tf, count=req.candle_count)
                except DataFetchError as e:
                    logger.error(f"[PORTFOLIO_BT] Data fetch failed for {sym}: {e}")
                    await ws_manager.broadcast_to_user(current_user.id, {"type": "backtest_error", "message": f"Data failed for {sym}: {e}"})
                    return

                def _index_candles(df):
                    if 'time' in df.columns:
                        return df.set_index(pd.to_datetime(df['time'], unit='s'))
                    return df

                indexed_by_tf = {tf: _index_candles(df).sort_index() for tf, df in candles_by_tf.items()}
                primary_sorted = indexed_by_tf[primary_tf]
                primary_times = primary_sorted.index.values
                # The shared feeder (strategies/bar_feed.py) — the same bar sequence the live
                # scan loop hands its engines, so a backtest and live see identical calls.
                from backend.strategies.bar_feed import BarFeed
                _feed = BarFeed(strategy_engine, sym, required_tfs)
                _feed.bind(indexed_by_tf)

                # Generate signals for this symbol
                sym_signals = []
                import numpy as np
                # `time` is used by the elapsed-time yield below. The
                # single-symbol route imports it in its own scope; this one did
                # not, so every portfolio run would have died with a NameError
                # on the first bar. Caught by pyflakes, not by a test — there is
                # no automated portfolio-backtest coverage.
                import time

                # Fires the frontend's tab auto-advance: the active tab follows
                # replay_leg_start unless the user has manually pinned one.
                replay.leg_start(slot_key, total_bars=max(0, len(primary_times) - 300))

                # Same hoisting as the single-symbol route — see the comment
                # block there. This loop runs once PER LEG, so the cost of
                # recomputing these per bar multiplies by the leg count.
                _rep_o = primary_sorted["open"].to_numpy(dtype=float)
                _rep_h = primary_sorted["high"].to_numpy(dtype=float)
                _rep_l = primary_sorted["low"].to_numpy(dtype=float)
                _rep_c = primary_sorted["close"].to_numpy(dtype=float)
                _rep_t = primary_times.astype("datetime64[s]").astype("int64")
                _warmup_cutoff = (
                    np.datetime64(datetime.fromisoformat(req.start_date))
                    if req.start_date else None
                )
                _tf_times_by_tf = {tf: indexed_by_tf[tf].index.values for tf in required_tfs}
                _last_yield = time.monotonic()

                for i in range(300, len(primary_times)):
                    # Elapsed-time yield rather than every-50-bars — see the
                    # single-symbol route. This is what keeps the WebSocket and
                    # the health poll alive through a long run.
                    _now = time.monotonic()
                    if (_now - _last_yield) > 0.04:
                        await asyncio.sleep(0)
                        _last_yield = time.monotonic()

                    if i % 600 == 0:
                        cur_state = USER_BACKTEST_STATE.get(current_user.id) or await _get_state()
                        if cur_state.get("status") == "cancelled":
                            raise Exception("Portfolio Backtest Cancelled")
                        
                        # Add progress update here for portfolio backtest
                        pct_within = i / len(primary_times)
                        pct = int(((sym_idx + pct_within) / total_symbols) * 80)
                        cur_state["progress"] = {"stage": f"Simulating {sym} ({sym_idx + 1}/{total_symbols})...", "pct": pct}
                        await _save_state(cur_state)
                        try:
                            asyncio.create_task(ws_manager.broadcast_to_user(current_user.id, {
                                "type": "backtest_progress", **cur_state["progress"]
                            }))
                        except: pass

                    current_time = primary_times[i]
                    is_warmup = _warmup_cutoff is not None and current_time < _warmup_cutoff

                    if not is_warmup:
                        replay.bar(slot_key, {
                            "time": int(_rep_t[i]),
                            "open": float(_rep_o[i]),
                            "high": float(_rep_h[i]),
                            "low": float(_rep_l[i]),
                            "close": float(_rep_c[i]),
                        })

                    sig = await _feed.step(i)

                    if sig and not is_warmup:
                        # The bar that PRODUCED the signal (i-1), as the single-symbol
                        # route stamps it ([P6.1]): the engine fills on the first bar of
                        # this leg whose open is after it, i.e. bar i's open, the price
                        # live gets. Stamping bar i made every portfolio entry one bar
                        # later than the same slot run alone.
                        sig_time = int(_rep_t[i - 1])
                        # [12.5/12.6/12.8] Stamp slot_id onto the signal's own
                        # metadata so risk/engine.py's slot-aware checks and
                        # CircuitBreaker.position_opened(slot_id=...) resolve
                        # correctly once this slot is in play.
                        _sig_metadata = dict(sig.metadata or {})
                        _sig_metadata["slot_id"] = slot_key
                        # [12.5] Each slot gets its OWN independent
                        # max_positions_per_symbol quota (not a shared
                        # symbol-wide counter) — this is what actually lets
                        # two strategies hold simultaneous positions on the
                        # same real symbol. Same value as the portfolio-wide
                        # setting; a per-slot override isn't exposed on
                        # PortfolioSymbolConfig yet.
                        _sig_metadata.setdefault("slot_max_positions", req.max_positions_per_symbol)
                        sym_signals.append({
                            "symbol": sig.symbol,
                            "_cache_key": slot_key,  # [12.8]
                            "strategy_name": strat_id,
                            "direction": sig.direction,
                            "time": sig_time,
                            "entry_price": sig.entry_price,
                            "stop_loss": sig.stop_loss,
                            "take_profit": sig.take_profit,
                            "timeframe": sig.timeframe,  # [12.10] see risk/engine.py's note
                            "confluence_score": sig.confluence_score,
                            "metadata": _sig_metadata,
                        })
                        replay.signal(slot_key, sym_signals[-1])

                        # Same runaway guard as the single-symbol route, per leg.
                        # It matters more here: a portfolio run loops this per
                        # symbol, so one misbehaving leg would otherwise hang the
                        # whole basket.
                        if len(sym_signals) >= MAX_SIGNALS_PER_RUN:
                            logger.error(
                                f"[PORTFOLIO_BT] {sym}: signal cap {MAX_SIGNALS_PER_RUN} hit at "
                                f"bar {i}/{len(primary_times)} — aborting this leg's signal "
                                f"generation and continuing with the rest of the portfolio."
                            )
                            break

                replay.leg_done(slot_key)

                # Use the primary timeframe candles as the simulation dataframe for this symbol
                primary_df = primary_sorted.copy()
                if 'time' not in primary_df.columns:
                    primary_df['time'] = pd.DatetimeIndex(primary_df.index).as_unit('s').asi8

                # [12.8] Keyed by slot_key, not bare `sym` — lets two rows
                # share `sym` under different strategies without colliding.
                portfolio_data[slot_key] = primary_df
                # Multi-timeframe candle sets for the HTF chart tabs, when the
                # strategy actually fetched M15/M5 (mirrors the single-symbol
                # /backtest endpoint's candles_m15_idx / candles_m5_idx).
                if "M15" in indexed_by_tf:
                    portfolio_data_m15[slot_key] = indexed_by_tf["M15"]
                if "M5" in indexed_by_tf:
                    portfolio_data_m5[slot_key] = indexed_by_tf["M5"]
                portfolio_signals[slot_key] = sym_signals
                portfolio_strategies[slot_key] = strategy_engine

                # Capture this symbol's strategy-engine logs before it goes out
                # of scope — without this, portfolio backtests never surface
                # any run log at all (unlike single-symbol runs).
                for entry in getattr(strategy_engine, 'run_logs', []):
                    tagged = dict(entry) if isinstance(entry, dict) else {"message": str(entry)}
                    tagged.setdefault("symbol", sym)
                    portfolio_run_logs.append(tagged)

                logger.info(f"[PORTFOLIO_BT] {sym}: {len(sym_signals)} signals from {len(primary_df)} bars")
                
                try:
                    asyncio.create_task(ws_manager.broadcast_to_user(current_user.id, {
                        "type": "activity_log",
                        "event": {
                            "time": datetime.now(timezone.utc).isoformat(),
                            "level": "INFO",
                            "category": "BACKTEST_LOG",
                            "message": f"Generated {len(sym_signals)} signals for {sym}"
                        }
                    }))
                except: pass

            # ── 3. Run Global Simulation ──
            current_state = await _get_state()
            current_state["progress"] = {"stage": "Running global portfolio simulation...", "pct": 85}
            await _save_state(current_state)
            await ws_manager.broadcast_to_user(current_user.id, {"type": "backtest_progress", **current_state["progress"]})

            portfolio_engine = PortfolioBacktestEngine(merged_risk_config, portfolio_slot_configs)
            # One-minute bars for slots whose target is smaller than their stop
            # (backtester/intrabar.py) - the same rule as a single-symbol run.
            for _key, _df in portfolio_data.items():
                _sym = symbol_map.get(_key, _key)
                if _sym in portfolio_engine.intrabar or _df is None or not len(_df):
                    continue
                _rc = portfolio_slot_configs.get(_key) or merged_risk_config
                _m1 = await _intrabar_minutes(type("R", (), {"symbol": _sym, "intrabar_resolution":
                                              getattr(req, "intrabar_resolution", None)})(),
                                              "M1" if _bar_seconds(_df) <= 60 else "M5",
                                              _rc, _df)
                if _m1 is not None:
                    from backend.backtester.intrabar import IntrabarResolver
                    portfolio_engine.intrabar[_sym] = IntrabarResolver(_m1)

            # [17.2] Progress during the global simulation. This is the same
            # thread-crossing problem as B4: `run` executes inside
            # `asyncio.to_thread`, so `asyncio.create_task` would raise
            # "no running event loop" and be swallowed. Capture the loop here
            # (still on it) and hand work back with run_coroutine_threadsafe.
            _pf_loop = asyncio.get_running_loop()
            _pf_last_emit = [0.0]

            # [merge] fraction signature, as above.
            def _pf_progress(fraction: float):
                import time as _t
                now = _t.monotonic()
                if now - _pf_last_emit[0] < 0.25:
                    return
                _pf_last_emit[0] = now
                # global simulation occupies the 85-98 band
                pct = min(98, 85 + int(13 * max(0.0, min(1.0, fraction))))
                payload = {"stage": "Running global portfolio simulation...", "pct": pct}
                try:
                    state = USER_BACKTEST_STATE.setdefault(current_user.id, {})
                    state["progress"] = payload
                    asyncio.run_coroutine_threadsafe(
                        _save_state({**state, "progress": payload}), _pf_loop)
                    asyncio.run_coroutine_threadsafe(
                        ws_manager.broadcast_to_user(
                            current_user.id, {"type": "backtest_progress", **payload}),
                        _pf_loop)
                except Exception as _e:
                    logger.warning(f"[PORTFOLIO_BT] progress emit failed: {_e}")

            results = await asyncio.to_thread(
                portfolio_engine.run,
                portfolio_data,
                portfolio_signals,
                req.initial_balance,
                portfolio_data_m15,
                portfolio_data_m5,
                symbol_map,  # [12.8]
                _pf_progress,
                portfolio_strategies,
                portfolio_exit_overrides,
            )

            # ── Sanitize and broadcast results ──
            import numpy as _np
            import math

            def _sanitize(obj):
                if isinstance(obj, dict):
                    return {k: _sanitize(v) for k, v in obj.items()}
                elif isinstance(obj, (list, tuple)):
                    return [_sanitize(v) for v in obj]
                elif isinstance(obj, (_np.bool_, bool)):
                    return bool(obj)
                elif isinstance(obj, (_np.integer, int)):
                    return int(obj)
                elif isinstance(obj, (_np.floating, float)):
                    if math.isnan(obj) or math.isinf(obj):
                        return None
                    return float(obj)
                elif isinstance(obj, _np.ndarray):
                    return _sanitize(obj.tolist())
                elif isinstance(obj, pd.Timestamp) or hasattr(obj, 'isoformat'):
                    return obj.isoformat()
                elif isinstance(obj, (str, type(None))):
                    return obj
                return str(obj)

            report = results.get("report")
            elapsed = (_time.time() - bt_start)
            total_trades = results.get("total_trades", 0)
            final_balance = results.get("final_balance", req.initial_balance)
            total_pnl = final_balance - req.initial_balance

            logger.info(f"[PORTFOLIO_BT] Complete in {elapsed:.1f}s — {total_trades} trades | PnL=${total_pnl:.2f}")
            bot_service.log_system_event(
                f"Portfolio backtest complete: {len(req.symbols)} symbols | {total_trades} trades | PnL=${total_pnl:.2f}",
                category="BACKTEST"
            )

            response = {
                "backtest_id": results.get("backtest_id", str(uuid.uuid4())),
                "portfolio": True,
                "symbols": sym_list,
                "initial_balance": req.initial_balance,
                "final_balance": final_balance,
                "total_trades": total_trades,
                "total_signals": results.get("total_signals", 0),
                "invalid_signals": results.get("invalid_signals", 0),
                "equity_curve": results.get("equity_curve", []),
                "trades": results.get("trades", []),
                "grouped_trades": results.get("grouped_trades", []),
                "rejection_funnel": results.get("rejection_funnel", {}),
                # [I4] see single-symbol route for rationale.
                "blocked_signals": results.get("blocked_signals", []),
                # [2.24] Distinguishes a drawdown-latched stretch from "no setups".
                "circuit_breaker_summary": results.get("circuit_breaker_summary", {}),
                # Per-symbol transaction costs the engine actually applied, with
                # provenance (USER / MT5 / ASSET_CLASS_DEFAULT) for each field.
                "cost_model": results.get("cost_model", {}),
                # [P1.2] What the stop-fill model actually charged this run.
                "fill_model": results.get("fill_model", {}),
                # [P5.9/P5.10] The overlap-aware verdict — read this before
                # profit_factor, which treats overlapping trades as independent.
                "significance": results.get("significance", {}),
                "params_snapshot": {
                    **(req.model_dump() if hasattr(req, "model_dump") else req.dict()),
                    "resolved_cost_model": results.get("cost_model", {}),
                },
                # [I2] Merge strategy + engine logs, then keep all WARNING/ERROR +
                # a sampled INFO tail instead of a flat last-100 slice.
                "run_logs": _filter_run_logs(portfolio_run_logs + results.get("run_logs", [])),
                "report": {
                    "win_rate": getattr(report, 'win_rate', 0) if report else results.get("win_rate", 0),
                    "profit_factor": getattr(report, 'profit_factor', 0) if report else results.get("profit_factor", 0),
                    "sharpe_ratio": getattr(report, 'sharpe_ratio', 0) if report else results.get("sharpe_ratio", 0),
                    "sortino_ratio": getattr(report, 'sortino_ratio', 0) if report else results.get("sortino_ratio", 0),
                    "max_drawdown_pct": getattr(report, 'max_drawdown_pct', 0) if report else results.get("max_drawdown_pct", 0),
                    "max_drawdown_pct_of_peak": getattr(report, 'max_drawdown_pct_of_peak', 0) if report else results.get("max_drawdown_pct_of_peak", 0),
                    "total_pnl": total_pnl,
                    "expectancy_r": getattr(report, 'expectancy_r', 0) if report else results.get("expectancy_r", 0),
                    "tp1_hit_rate": getattr(report, 'tp1_hit_rate', 0) if report else 0,
                    "tp2_hit_rate": getattr(report, 'tp2_hit_rate', 0) if report else 0,
                    "tp3_hit_rate": getattr(report, 'tp3_hit_rate', 0) if report else 0,
                    "tp4_hit_rate": getattr(report, 'tp4_hit_rate', 0) if report else 0,
                    "tp5_hit_rate": getattr(report, 'tp5_hit_rate', 0) if report else 0,
                    "sl_hit_rate": getattr(report, 'sl_hit_rate', 0) if report else 0,
                    "be_hit_rate": getattr(report, 'be_hit_rate', 0) if report else 0,
                    "trail_hit_rate": getattr(report, 'trail_hit_rate', 0) if report else 0,
                    "max_consecutive_wins": getattr(report, 'max_consecutive_wins', 0) if report else 0,
                    "max_consecutive_losses": getattr(report, 'max_consecutive_losses', 0) if report else 0,
                    # FIX: these two were missing entirely from the portfolio response.
                    # The frontend only renders the Win Rate by Score/Confirmation/Bias
                    # panels when `report.confluence_stats || report.bias_stats` is
                    # truthy — with the keys absent, that check was always false for
                    # every portfolio backtest (multi-symbol runs), regardless of
                    # whether the underlying trades had confluence/bias data.
                    "bias_stats": getattr(report, 'bias_stats', {}) if report else {},
                    "confluence_stats": getattr(report, 'confluence_stats', {}) if report else {},
                },
                "log_session_id": log_session_id,
            }

            # [Phase 13 section C.7] Continuous per-leg series for replay-mode
            # scrubbing, keyed by slot_id to match the tab strip.
            try:
                response["replay"] = replay.series_payload()
                replay.done()
                logger.info(f"[replay] portfolio run complete: {replay.stats}")
            except Exception as e:
                logger.warning(f"[replay] series attach failed (chart only, run unaffected): {e}")

            # Off the event loop, as the single-symbol route does: every leg's
            # chart slices plus the replay series is millions of objects.
            sanitized = await asyncio.to_thread(_sanitize, response)
            # Release the engine output and every leg's frames and signals before
            # the result is kept: a portfolio run otherwise holds several copies of
            # itself at the moment pm2's 2 GB restart threshold matters most.
            results = None
            response = None
            for _held in (portfolio_data, portfolio_data_m15, portfolio_data_m5, portfolio_signals):
                try:
                    _held.clear()
                except Exception as _free_exc:
                    logger.debug(f"[PORTFOLIO_BT] could not release a held frame: {_free_exc}")
            current_state = await _get_state()
            current_state["status"] = "complete"
            current_state["progress"] = {"stage": "complete", "pct": 100}
            # Keep the FULL result (with chart_data) server-side — this is
            # what /backtest_result/trade/{group_id}/chart reads from on demand.
            current_state["result"] = sanitized

            # Save first, then announce with the headline only — see the
            # single-symbol route. This route used to push the whole run, every
            # leg's chart slices included, through one WebSocket frame.
            await _save_state(current_state)
            await ws_manager.broadcast_to_user(current_user.id, _completion_envelope(sanitized))

            # The same report as the single-symbol route: a portfolio run that
            # takes no trades has to say why just as much as one symbol does.
            try:
                from backend.services import rejection_report as _rr
                _f = (sanitized or {}).get("rejection_funnel") or {}
                _t = _rr.totals(_f)
                _syms = ", ".join(getattr(req, "symbols", None) or [])[:120]
                await _rr.notify(
                    _f,
                    title=(f"Portfolio backtest finished - {_t['approved']:,} of "
                           f"{_t['raised']:,} signals taken"),
                    subtitle=_syms or "portfolio run")
            except Exception as _exc:                       # noqa: BLE001
                logger.warning(f"[PORTFOLIO_BT] rejection report not sent: {_exc}")

        except Exception as e:
            import traceback
            logger.error(f"[PORTFOLIO_BT] Error: {e}\n{traceback.format_exc()}")
            current_state = await _get_state()
            current_state["status"] = "error"
            current_state["progress"] = {"stage": "error", "message": str(e), "pct": 0}
            current_state["result"] = None
            try:
                await ws_manager.broadcast_to_user(current_user.id, {"type": "backtest_error", "message": str(e)})
            except Exception as _ws_exc:
                logger.warning(f"[PORTFOLIO_BT] could not push the error to the UI: {_ws_exc}")
            await _save_state(current_state)
            from backend.services.bot_service import bot_service
            bot_service.log_system_event(f"Portfolio backtest failed: {e!s}", category="BACKTEST", level="ERROR")
        finally:
            log_hub.end_session(log_session_id)

    background_tasks.add_task(_run_portfolio_task)
    return {
        "status": "started",
        "message": f"Portfolio backtest queued for {len(req.symbols)} symbol(s).",
        "log_session_id": log_session_id,
    }

@router.get("/backtests")
async def list_backtests(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """List all saved backtests for the authenticated user."""
    result = await db.execute(
        select(BacktestRun)
        .options(defer(BacktestRun.run_logs), defer(BacktestRun.params_snapshot))
        .where(BacktestRun.user_id == current_user.id)
        .order_by(desc(BacktestRun.created_at))
    )
    runs = result.scalars().all()
    return [{
        "id": r.id,
        "strategy_id": r.strategy_id,
        "symbol": r.symbol,
        "title": r.title or r.symbol,
        "total_trades": r.total_trades,
        "win_rate": r.win_rate,
        "sharpe_ratio": r.sharpe_ratio,
        "total_pnl": r.total_pnl,
        "max_drawdown_pct": r.max_drawdown_pct,
        "profit_factor": r.profit_factor,
        "created_at": r.created_at,
        "notes_preview": r.notes[:50] + "..." if getattr(r, "notes", None) else None,
    } for r in runs]

def safe_json_loads(data, default=None):
    if not data:
        return default if default is not None else {}
    try:
        return json.loads(data)
    except (json.JSONDecodeError, TypeError):
        return default if default is not None else {}


def _slim_sub_trades(sub_trades: list) -> list:
    """
    Strip heavy/duplicative fields (original_signal, metadata, and all but
    the first leg's entry_snapshot_b64) before persisting a group's
    sub_trades — see the matching helper/comment in backend/backtester/runner.py.
    """
    slim = []
    for i, t in enumerate(sub_trades or []):
        if not isinstance(t, dict):
            continue
        st = {k: v for k, v in t.items() if k not in ("original_signal", "metadata")}
        if i > 0:
            st.pop("entry_snapshot_b64", None)
        slim.append(st)
    return slim

# Chart slices of a saved trade: loaded only by the per-trade chart endpoint.
_SAVED_CHART_DEFER = tuple(
    defer(getattr(BacktestTrade, _c)) for _c in ("chart_data", "chart_data_h1", "chart_data_m15", "chart_data_m5")
    if hasattr(BacktestTrade, _c)
)


def _saved_group_out(t, run, include_smc: bool = True, for_page: bool = False) -> dict:
    """One saved trade row as a trade group, shared by /backtests/{id} and its
    trade pages. Never touches the deferred chart columns."""
    sub_trades = safe_json_loads(t.sub_trades, [])
    tp_count = len(sub_trades)
    tp_wins = sum(1 for st in sub_trades if st.get("pnl", 0) > 0)
    tp_losses = tp_count - tp_wins
    duration = 0
    if t.entry_time and t.exit_time:
        duration = int((t.exit_time - t.entry_time).total_seconds() / 60)

    out = {
        "group_id": str(t.id),
        "symbol": t.symbol,
        "direction": t.direction,
        "entry_price": t.entry_price,
        "exit_price": t.exit_price,
        "stop_loss": t.stop_loss,
        "pnl": t.pnl,
        "combined_pnl": t.pnl,
        "exit_reason": t.exit_reason,
        "tp_level_hit": t.tp_level_hit,
        "balance_before": t.balance_before,
        "balance_after": t.balance_after,
        "tp1_price": t.tp1_price,
        "tp2_price": t.tp2_price,
        "tp3_price": t.tp3_price,
        "tp4_price": t.tp4_price,
        "tp5_price": t.tp5_price,
        "pnl_r": t.pnl_r,
        "planned_rr": t.planned_rr,
        "realized_rr": t.realized_rr,
        "entry_time": t.entry_time.isoformat() if t.entry_time else None,
        "entry_time_iso": t.entry_time.isoformat() if t.entry_time else None,
        "exit_time": t.exit_time.isoformat() if t.exit_time else None,
        "exit_time_iso": t.exit_time.isoformat() if t.exit_time else None,
        "duration_minutes": duration,
        "entry_session": getattr(t, "session", None) or "UNKNOWN",
        "tp_count": tp_count,
        "tp_wins": tp_wins,
        "tp_losses": tp_losses,
        "be_applied": t.be_applied,
        "trail_method": t.trail_method,
        "mae_pips": t.mae_pips,
        "mfe_pips": t.mfe_pips,
        "confluence_score": t.confluence_score,
        "strategy_id": getattr(t, "strategy_id", None) or run.strategy_id,
        "smc_data": safe_json_loads(t.smc_data, {}) if include_smc else {},
        "sub_trades": sub_trades,
        # runner.py's _slim_sub_trades keeps entry_snapshot_b64 on
        # sub_trades[0] specifically (it's identical across every leg of
        # a group, so it's stripped from legs 1+ to save space, not
        # dropped entirely). Read it back from there instead of
        # hardcoding "" and silently losing the saved snapshot image.
        "entry_snapshot_b64": (sub_trades[0].get("entry_snapshot_b64", "") if sub_trades else "")
    }
    # A trade page leaves the snapshot to the per-trade chart endpoint.
    return _page_slim_one(out) if for_page else out


@router.get("/backtests/{backtest_id}")
async def get_backtest(
    backtest_id: str,
    include_trades: bool = True,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get full backtest detail with all trades, equity data, and session breakdown.

    `include_trades=false` returns everything but the trade groups (count in
    `trade_groups_total`); the page then reads /backtests/{id}/trades. The chart
    columns are never loaded here — each trade's chart has its own endpoint."""
    result = await db.execute(
        select(BacktestRun)
        .options(selectinload(BacktestRun.trades).options(
            *_SAVED_CHART_DEFER, *(() if include_trades else (defer(BacktestTrade.smc_data),))))
        .where(BacktestRun.id == backtest_id, BacktestRun.user_id == current_user.id)
    )
    run = result.scalar_one_or_none()
    if not run:
        raise HTTPException(status_code=404, detail="Backtest not found")

    # Build equity curve from trades
    equity_curve = []
    initial_balance = 10000.0  # Default; should come from params_snapshot
    params = {}
    try:
        params = safe_json_loads(run.params_snapshot, {})
        initial_balance = params.get("initial_balance", 10000.0)
    except Exception as _snap_exc:
        # The equity curve below is built from this balance, so falling back to
        # 10,000 silently would draw a curve for an account that never existed.
        logger.warning(
            f"[BACKTEST] run {getattr(run, 'id', '?')}: unreadable params_snapshot "
            f"({_snap_exc}) - the equity curve assumes a $10,000 starting balance")

    balance = initial_balance

    equity_curve.append(balance)
    for t in run.trades:
        balance += (t.pnl or 0)
        equity_curve.append(round(balance, 2))

    # TP distribution
    tp_dist = {"TP1": 0, "TP2": 0, "TP3": 0, "TP4": 0, "TP5": 0, "SL": 0, "TRAIL": 0, "BE": 0}
    session_stats = {
        "LONDON": {"wins": 0, "total": 0}, 
        "NY": {"wins": 0, "total": 0}, 
        "LONDON/NY": {"wins": 0, "total": 0},
        "ASIAN": {"wins": 0, "total": 0},
        "UNKNOWN": {"wins": 0, "total": 0}
    }

    for t in run.trades:
        reason = t.exit_reason or ""
        if reason in tp_dist:
            tp_dist[reason] += 1
        elif reason == "SL":
            tp_dist["SL"] += 1

        # Session breakdown (if available)
        session = getattr(t, "session", None) or "UNKNOWN"
        if session not in session_stats:
            session = "UNKNOWN"
        
        session_stats[session]["total"] += 1
        if (t.pnl or 0) > 0:
            session_stats[session]["wins"] += 1

    session_win_rates = {}
    for sess, data in session_stats.items():
        key = "OVERLAP" if sess == "LONDON/NY" else sess
        session_win_rates[key] = data["wins"] / data["total"] if data["total"] > 0 else 0

    grouped_trades_out = [_saved_group_out(t, run, include_smc=include_trades) for t in run.trades]

    resp = {
        "run": {
            "id": run.id,
            "symbol": run.symbol,
            "title": run.title or run.symbol,
            "strategy_id": run.strategy_id,
            "total_trades": run.total_trades,
            "win_rate": run.win_rate,
            "total_pnl": run.total_pnl,
            "initial_balance": initial_balance,
            "final_balance": round(balance, 2),
            "sharpe_ratio": run.sharpe_ratio,
            "profit_factor": run.profit_factor,
            "max_drawdown_pct": run.max_drawdown_pct,
            "tp1_hit_rate": run.tp1_hit_rate,
            "tp2_hit_rate": run.tp2_hit_rate,
            "tp3_hit_rate": run.tp3_hit_rate,
            "tp4_hit_rate": run.tp4_hit_rate,
            "tp5_hit_rate": run.tp5_hit_rate,
            "be_hit_rate": run.be_hit_rate,
            "trail_hit_rate": run.trail_hit_rate,
            "start_date": run.start_date,
            "end_date": run.end_date,
            "created_at": run.created_at,
            "notes": run.notes,
            "params_snapshot": params,
            "bias_stats": run.bias_stats or {},
            "confluence_stats": run.confluence_stats or {},
        },
        "grouped_trades": grouped_trades_out,
        "equity_curve": equity_curve,
        "tp_distribution": tp_dist,
        "session_win_rates": session_win_rates,
        "run_logs": [],  # Stripped to prevent UI freeze
    }

    try:
        import dataclasses

        from backend.analytics.reports import generate_risk_report
        risk_report = generate_risk_report(
            grouped_trades_out,
            initial_balance=initial_balance,
            # Score a saved run on the basis it was RUN with, not today's default.
            sizing_basis=(params or {}).get("sizing_basis") or "STATIC",
        )
        resp["report"] = dataclasses.asdict(risk_report)
        resp["session_win_rates"] = {
            "LONDON": risk_report.london_win_rate,
            "NY": risk_report.ny_win_rate,
            "OVERLAP": risk_report.overlap_win_rate,
            "ASIAN": risk_report.asian_win_rate,
            "UNKNOWN": risk_report.other_win_rate
        }
        
        # Prefer the persisted values (computed once, right after the backtest
        # ran, while original_signal/metadata were still in memory) over
        # recomputing from grouped_trades_out here — that data has already
        # been stripped for storage (see runner.py's _slim_sub_trades), so a
        # from-scratch recompute can only ever produce a degenerate
        # by_confirmation breakdown. Fall back to the fresh recompute only
        # for backtests saved before these columns existed.
        resp["report"]["bias_stats"] = run.bias_stats or risk_report.bias_stats
        resp["report"]["confluence_stats"] = run.confluence_stats or risk_report.confluence_stats
        resp["report"]["sortino_ratio"] = run.sortino_ratio or risk_report.sortino_ratio
        resp["report"]["expectancy_r"] = run.expectancy_r or risk_report.expectancy_r
    except Exception as e:
        import logging
        logging.error(f"Failed to generate full risk report on the fly: {e}")

    if not include_trades:
        resp["trade_groups_total"] = len(resp.get("grouped_trades") or [])
        resp["grouped_trades"] = []
        resp["trades_paged"] = True
    return resp


@router.get("/backtests/{backtest_id}/trades")
async def get_backtest_trades_page(
    backtest_id: str,
    offset: int = 0,
    limit: int = 250,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """One page of a saved run's trade groups, in the order /backtests/{id} lists them."""
    offset = max(0, int(offset))
    limit = max(1, min(_TRADE_PAGE_MAX, int(limit)))
    result = await db.execute(
        select(BacktestRun)
        .options(selectinload(BacktestRun.trades).options(*_SAVED_CHART_DEFER, defer(BacktestTrade.smc_data)))
        .where(BacktestRun.id == backtest_id, BacktestRun.user_id == current_user.id)
    )
    run = result.scalar_one_or_none()
    if not run:
        raise HTTPException(status_code=404, detail="Backtest not found")
    from fastapi.responses import Response
    rows = list(run.trades)
    items = [_saved_group_out(t, run, include_smc=False, for_page=True) for t in rows[offset:offset + limit]]
    return Response(content=_page_bytes(items, offset, limit, len(rows), backtest_id), media_type="application/json")


@router.get("/backtests/{backtest_id}/trade/{group_id}/chart")
async def get_saved_trade_chart(
    backtest_id: str,
    group_id: str,
    tf: str | None = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Fetch massive chart data for a specific trade separately to prevent UI freeze."""
    try:
        group_id_int = int(group_id)
    except (TypeError, ValueError):
        # Not a valid BacktestTrade row id — e.g. a stale unsaved-run UUID
        # group_id being used against the saved-backtest endpoint by mistake.
        raise HTTPException(status_code=404, detail="Trade not found")

    # Ownership check — every other saved-backtest endpoint scopes by
    # user_id (see get_backtest / delete_backtest above); this one didn't,
    # which let any authenticated user read another user's chart data for a
    # guessed/enumerated backtest_id.
    owner_check = await db.execute(
        select(BacktestRun.id).where(BacktestRun.id == backtest_id, BacktestRun.user_id == current_user.id)
    )
    if owner_check.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Backtest not found")

    result = await db.execute(
        select(BacktestTrade)
        .where(BacktestTrade.backtest_id == backtest_id, BacktestTrade.id == group_id_int)
    )
    t = result.scalar_one_or_none()
    if not t:
        raise HTTPException(status_code=404, detail="Trade not found")
        
    return _trade_chart_payload({
        "chart_data": safe_json_loads(t.chart_data, []),
        "chart_data_m15": safe_json_loads(t.chart_data_m15, []),
        "chart_data_m5": safe_json_loads(t.chart_data_m5, []),
        "chart_data_h1": safe_json_loads(getattr(t, "chart_data_h1", None), []),
        "entry_time": t.entry_time,
        "exit_time": t.exit_time,
        "smc_data": safe_json_loads(t.smc_data, {}),
        "sub_trades": safe_json_loads(t.sub_trades, []),
    }, tf)


@router.get("/backtest_result/replay")
async def get_replay_series(
    current_user: User = Depends(get_current_user),
):
    """
    [Phase 13 section C.7] The continuous per-leg bar series for the current
    run, for replay-mode scrubbing.

    Deliberately NOT included in the completion WebSocket payload: for a
    multi-leg portfolio run this is the single largest object in the result,
    and the client already streamed it live. It is fetched here only when a
    page reload or a revisit means the client no longer has it.
    """
    state = USER_BACKTEST_STATE.get(current_user.id)
    if state is None and HAS_REDIS and redis_client and redis_client.redis:
        try:
            data = await redis_client.redis.get(f"backtest_state:{current_user.id}")
            if data:
                state = json.loads(data)
        except Exception as _redis_exc:
            logger.debug(f"[BACKTEST] Redis state read failed: {_redis_exc}")

    if not state or not state.get("result"):
        raise HTTPException(status_code=404, detail="No active or completed backtest found")

    replay = state["result"].get("replay")
    if replay and replay.get("series"):
        return {**replay, "available": True, "reconstructed": False}

    # No stored series — rebuild from the run's grouped trades, the same way the
    # saved-run endpoint does. Covers a result produced before the replay stream
    # existed, and one whose live stream failed mid-run.
    #
    # Deliberately NOT a 404: the client needs to tell "ask again later" (no run
    # yet) apart from "this is all there will ever be".
    groups = state["result"].get("grouped_trades") or []

    class _G:
        """
        Attribute view over a grouped-trade dict.

        `_replay_from_trades` reads via getattr because its primary caller passes
        ORM rows; this adapts the in-memory dict shape to the same interface.
        `entry_price`/`pnl` differ in name between the two shapes, so they are
        mapped rather than passed straight through.
        """
        _ALIAS = {"pnl": "combined_pnl", "tp1_price": "take_profit"}

        def __init__(self, d):
            self._d = d

        def __getattr__(self, k):
            if k in self._ALIAS and self._ALIAS[k] in self._d:
                return self._d[self._ALIAS[k]]
            return self._d.get(k)

    rebuilt = _replay_from_trades([_G(g) for g in groups],
                                  state["result"].get("symbol"))
    return {**rebuilt, "available": bool(rebuilt["series"])}


def _replay_from_trades(trades: list, fallback_symbol: str | None = None) -> dict:
    """
    Rebuild a replay payload from a saved run's per-trade chart data.

    Runs saved before `replay_data` existed have no continuous series — but they
    DO carry a candle window around every trade (`chart_data*`, +/-30 bars, three
    timeframes). Stitching those windows together, de-duplicated and sorted, gives
    a series that covers exactly the parts of the run where something happened.

    It is not the same thing as the live series: there are gaps between trades,
    because nothing was recorded there. That is honest — and for reviewing a
    finished run it is arguably the more useful view, since the empty stretches
    carried no trades to look at. The response says `reconstructed: True` so the
    client can label it rather than implying continuity it does not have.
    """
    def _load(value, default):
        """
        Accept both storage shapes.

        A saved trade holds these fields as JSON STRINGS (SQLAlchemy Text
        columns); an in-memory grouped trade holds them as live lists/dicts.
        `safe_json_loads` returns the default for a non-string, so calling it on
        the in-memory shape would silently discard the data — which is exactly
        the bug this helper exists to avoid.
        """
        if value is None:
            return default
        if isinstance(value, (list, dict)):
            return value
        return safe_json_loads(value, default)

    series: dict[str, list] = {}
    signals: dict[str, list] = {}

    for t in trades or []:
        sym = (getattr(t, "symbol", None) or fallback_symbol or "UNKNOWN")
        slot = sym
        # Prefer the richest timeframe actually stored for this trade.
        bars = []
        for field in ("chart_data_m5", "chart_data_m15", "chart_data"):
            raw = _load(getattr(t, field, None), [])
            if raw and len(raw) > len(bars):
                bars = raw
        if bars:
            series.setdefault(slot, []).extend(bars)

        entry_t = getattr(t, "entry_time", None)
        if entry_t is not None:
            try:
                ts = int(entry_t.timestamp()) if hasattr(entry_t, "timestamp") else int(entry_t)
            except Exception:
                ts = 0
            smc = _load(getattr(t, "smc_data", None), {}) or {}
            markings = (smc.get("boxes") or []) + (smc.get("lines") or []) + (smc.get("markers") or [])
            signals.setdefault(slot, []).append({
                "slot_id": slot,
                "time": ts,
                "direction": getattr(t, "direction", None),
                "entry": getattr(t, "entry_price", None),
                "sl": getattr(t, "stop_loss", None),
                "tp": getattr(t, "tp1_price", None),
                "confluence_score": getattr(t, "confluence_score", None),
                "strategy_id": getattr(t, "strategy_id", None),
                "exit_reason": getattr(t, "exit_reason", None),
                "pnl": getattr(t, "pnl", None),
                "markings": markings,
                "confluence_summary": smc.get("confluence_summary", {}),
            })

    # De-duplicate by timestamp and sort — the per-trade windows overlap wherever
    # two trades were close together, and the chart requires strictly ascending
    # unique times or it silently drops bars.
    cleaned: dict[str, list] = {}
    for slot, bars in series.items():
        seen: dict[int, dict] = {}
        for b in bars:
            try:
                seen[int(b["time"])] = b
            except (KeyError, TypeError, ValueError):
                continue
        cleaned[slot] = [seen[k] for k in sorted(seen)]

    legs = [
        {"slot_id": slot, "symbol": slot, "strategy_id": None, "timeframe": None}
        for slot in sorted(cleaned)
    ]
    return {
        "run_id": None,
        "mode": "portfolio" if len(legs) > 1 else "single",
        "legs": legs,
        "series": cleaned,
        "signals": signals,
        "reconstructed": True,
    }


@router.get("/backtests/{backtest_id}/replay")
async def get_saved_replay_series(
    backtest_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Replay series for a SAVED run. Ownership-scoped, like every other saved-run route.

    Falls back to reconstructing from per-trade chart data when the run predates
    `replay_data`, so an old saved backtest still replays rather than showing an
    empty panel.
    """
    result = await db.execute(
        select(BacktestRun)
        .options(selectinload(BacktestRun.trades))
        .where(BacktestRun.id == backtest_id, BacktestRun.user_id == current_user.id)
    )
    run = result.scalar_one_or_none()
    if not run:
        raise HTTPException(status_code=404, detail="Backtest not found")

    payload = safe_json_loads(getattr(run, "replay_data", None), None)
    if payload and payload.get("series"):
        return {**payload, "available": True, "reconstructed": False}

    rebuilt = _replay_from_trades(list(run.trades or []), run.symbol)
    return {**rebuilt, "available": bool(rebuilt["series"])}


@router.get("/backtest_result/trade/{group_id}/chart")
async def get_unsaved_trade_chart(
    group_id: str,
    tf: str | None = None,
    current_user: User = Depends(get_current_user),
):
    """One trade of the current run: with `tf`, just that timeframe trimmed around
    the trade, plus the panel fields the paged trade list leaves out."""
    state = USER_BACKTEST_STATE.get(current_user.id)
    if state is None and HAS_REDIS and redis_client and redis_client.redis:
        try:
            data = await redis_client.redis.get(f"backtest_state:{current_user.id}")
            if data:
                state = json.loads(data)
        except Exception as _redis_exc:
            logger.debug(f"[BACKTEST] Redis state read failed: {_redis_exc}")
    if not state or not state.get("result"):
        raise HTTPException(status_code=404, detail="No active or completed backtest found")
    result = state["result"]
    index = _cached(_GROUP_INDEX, current_user.id, result, lambda: {
        t.get("group_id"): t for t in (result.get("grouped_trades") or []) if isinstance(t, dict)})
    trade = index.get(group_id)
    if not trade:
        raise HTTPException(status_code=404, detail="Trade not found in current backtest")
    return _trade_chart_payload(trade, tf)


@router.delete("/backtests/{backtest_id}")
async def delete_backtest(
    backtest_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Delete a saved backtest and all associated trades."""
    result = await db.execute(
        select(BacktestRun).where(BacktestRun.id == backtest_id, BacktestRun.user_id == current_user.id)
    )
    run = result.scalar_one_or_none()
    if not run:
        raise HTTPException(status_code=404, detail="Backtest not found")
    await db.delete(run)
    await db.commit()
    return {"deleted": True}
@router.post("/backtests/{backtest_id}/save")
async def save_backtest_from_client(
    backtest_id: str,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Save a discarded backtest from the client."""
    import json
    from datetime import datetime

    from sqlalchemy.future import select

    from backend.data.models import BacktestRun
    
    raw_data = await request.json()
    data = raw_data.get("backtest_data", raw_data)
    
    # Check if already exists
    res = await db.execute(select(BacktestRun).where(BacktestRun.id == backtest_id))
    if res.scalars().first():
        return {"status": "ok", "message": "Already saved"}

    # Save from the server's own copy of the run while it still holds it: that
    # copy is complete (every trade's chart slices, the full equity curve, the
    # replay), and the page no longer uploads megabytes it only received in lean
    # form. The page's own fields (title, notes, symbol, strategy, risk_config)
    # still win. `save_mode: "SERVER"` asks for exactly this and gets 409 when the
    # run is gone (e.g. after a restart), so the page can resend the full body.
    _srv = USER_BACKTEST_STATE.get(current_user.id)
    _srv_result = _srv.get("result") if isinstance(_srv, dict) else None
    if isinstance(_srv_result, dict) and _srv_result.get("backtest_id") == backtest_id:
        _client_meta = {k: v for k, v in data.items()
                        if k in ("title", "notes", "symbol", "strategy_id", "risk_config")}
        data = {**_srv_result, **_client_meta}
    elif raw_data.get("save_mode") == "SERVER":
        raise HTTPException(status_code=409, detail="This run is no longer held on the server; send the full result.")

    report = data.get("report", {})
    
    # [B8] Default the stored range to what the run actually REQUESTED, not to
    # "now". A zero-trade run has no trades to derive dates from, so both ends
    # collapsed to the save timestamp — which is why 9 of the 57 saved runs show
    # start_date == end_date == the moment Save was clicked, losing the one piece
    # of context needed to reproduce them. The requested window is right there in
    # the payload; use it, and only refine from the trades when there are any.
    _req_params = data.get("params_snapshot") or data.get("risk_config") or {}

    def _parse_req_date(key):
        raw = _req_params.get(key) if isinstance(_req_params, dict) else None
        if not raw:
            return None
        try:
            return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).replace(tzinfo=None)
        except (ValueError, TypeError):
            return None

    _now = datetime.now(timezone.utc).replace(tzinfo=None)
    start_date = _parse_req_date("start_date") or _now
    end_date = _parse_req_date("end_date") or _now
    trades = data.get("grouped_trades", data.get("trades", []))
    if trades:
        try:
            valid_start = []
            valid_end = []
            for t in trades:
                # Try iso strings first
                t_start_iso = t.get("entry_time_iso")
                t_end_iso = t.get("exit_time_iso") or t.get("entry_time_iso")
                
                # If missing, try epoch timestamps
                if not t_start_iso and t.get("entry_time"):
                    t_start_iso = datetime.fromtimestamp(t["entry_time"], timezone.utc).isoformat()
                if not t_end_iso:
                    if t.get("exit_time"):
                        t_end_iso = datetime.fromtimestamp(t["exit_time"], timezone.utc).isoformat()
                    elif t.get("entry_time"):
                        t_end_iso = datetime.fromtimestamp(t["entry_time"], timezone.utc).isoformat()
                
                if t_start_iso:
                    # Clean up 'Z' if present
                    valid_start.append(datetime.fromisoformat(t_start_iso.replace('Z', '+00:00')).replace(tzinfo=None))
                if t_end_iso:
                    valid_end.append(datetime.fromisoformat(t_end_iso.replace('Z', '+00:00')).replace(tzinfo=None))

            if valid_start:
                start_date = min(valid_start)
            if valid_end:
                end_date = max(valid_end)
        except Exception as e:
            logger.warning(f"Failed to parse dates for backtest {backtest_id}: {e}")

    import asyncio as _asyncio
    _replay_json, _run_logs_json = await _asyncio.to_thread(lambda: (
        json.dumps(data.get("replay"), default=str) if data.get("replay") else None,
        json.dumps(data.get("run_logs", []), default=str),
    ))

    run = BacktestRun(
        id=backtest_id,
        user_id=current_user.id,
        strategy_id=data.get("strategy_id", "VWAP_v1"),
        symbol=data.get("symbol", "Volatility 75 Index"),
        # User-supplied title takes priority. Falls back to symbol so
        # single-symbol saves (which didn't bother typing a title) still get
        # a sensible default, matching prior behavior for that case only.
        title=(data.get("title") or "").strip() or data.get("symbol", "Volatility 75 Index"),
        start_date=start_date,
        end_date=end_date,
        # params_snapshot records the RUN CONFIGURATION only. bias_stats and
        # confluence_stats used to be stuffed in here as well, which is why the
        # dedicated columns below were empty on every saved run: this path
        # simply never passed them to the model, so SQLAlchemy applied its
        # `default={}`. Analysis code reads the columns, not the blob, so all
        # 57 historical runs looked like they had no analytics at all.
        params_snapshot=json.dumps(data.get("risk_config", {})),
        # The three analytics columns, now actually populated on this path.
        # runner.py's server-side save has always set these correctly; the
        # client "Save" button path had not, and the client path is the one
        # that produced every saved run.
        rejection_funnel=data.get("rejection_funnel", report.get("rejection_funnel", {})) or {},
        bias_stats=report.get("bias_stats", {}) or {},
        confluence_stats=report.get("confluence_stats", {}) or {},
        notes=data.get("notes", ""),
        total_trades=data.get("total_trades", report.get("total_trades", 0)),
        win_rate=data.get("win_rate", report.get("win_rate", 0)),
        profit_factor=data.get("profit_factor", report.get("profit_factor", 0)),
        sharpe_ratio=data.get("sharpe_ratio", report.get("sharpe_ratio", 0)),
        sortino_ratio=data.get("sortino_ratio", report.get("sortino_ratio", 0)),
        expectancy_r=data.get("expectancy_r", report.get("expectancy_r", 0)),
        max_drawdown_pct=data.get("max_drawdown_pct", report.get("max_drawdown_pct", 0)),
        total_pnl=data.get("total_pnl", report.get("total_pnl", 0)),
        tp1_hit_rate=report.get("tp1_hit_rate", 0),
        tp2_hit_rate=report.get("tp2_hit_rate", 0),
        tp3_hit_rate=report.get("tp3_hit_rate", 0),
        tp4_hit_rate=report.get("tp4_hit_rate", 0),
        tp5_hit_rate=report.get("tp5_hit_rate", 0),
        sl_hit_rate=report.get("sl_hit_rate", 0),
        be_hit_rate=report.get("be_hit_rate", 0),
        trail_hit_rate=report.get("trail_hit_rate", 0),
        run_logs=_run_logs_json,
        # [Phase 13 section C.7] See runner.py — same field, client-save path.
        replay_data=_replay_json,
    )
    
    db.add(run)
    
    # Inject chart data back from state since frontend strips it to save bandwidth
    state_trades = []
    try:
        # USER_BACKTEST_STATE is this module's global. It was re-imported here,
        # which made the name LOCAL to the whole function — so the server-copy
        # lookup near the top raised UnboundLocalError and every save failed with
        # a CORS-less 500 the browser reports as "Network Error".
        state = USER_BACKTEST_STATE.get(current_user.id)
        if state and state.get("result"):
            state_result = state["result"]
            # USER_BACKTEST_STATE is a single slot per user, not per-backtest —
            # if the user ran ANY other backtest (even just a preview) between
            # finishing this run and clicking Save, this slot now belongs to a
            # different run entirely. Using it anyway means every group_id
            # lookup below silently misses, and since the frontend's own copy
            # of `trades` already had chart_data stripped before the save
            # request was sent, BOTH sources end up empty with no error raised
            # anywhere — exactly the "chart_data": [] symptom. Check the id
            # actually matches before trusting it.
            if state_result.get("backtest_id") == backtest_id:
                state_trades = state_result.get("grouped_trades", [])
            else:
                logger.warning(
                    f"[save_backtest] USER_BACKTEST_STATE for user={current_user.id} holds "
                    f"backtest_id={state_result.get('backtest_id')!r}, not the one being saved "
                    f"({backtest_id!r}) — likely another backtest ran in between. chart_data for "
                    f"this save will be empty for every trade."
                )
    except Exception as e:
        import logging
        logging.error(f"Failed to load state for chart injection: {e}")
    
    # Thousands of trades, each serialising its chart slices: built in a
    # worker thread (ORM objects need no session until db.add), with the
    # state lookup indexed instead of a scan per trade.
    state_by_gid = {st.get("group_id"): st for st in state_trades if isinstance(st, dict)}

    def _build_trade_rows():
        rows = []
        for t in trades:
            group_id = t.get("group_id")
            state_t = state_by_gid.get(group_id, {})
        
            t["chart_data"] = state_t.get("chart_data", t.get("chart_data", []))
            t["chart_data_m15"] = state_t.get("chart_data_m15", t.get("chart_data_m15", []))
            t["chart_data_m5"] = state_t.get("chart_data_m5", t.get("chart_data_m5", []))
            t["chart_data_h1"] = state_t.get("chart_data_h1", t.get("chart_data_h1", []))

            try:
                etime = t.get("entry_time_iso") or t.get("entry_time")
                if isinstance(etime, (int, float)):
                    entry_time = datetime.fromtimestamp(etime)
                else:
                    entry_time = datetime.fromisoformat(etime).replace(tzinfo=None) if etime else None
                
                xtime = t.get("exit_time_iso") or t.get("exit_time")
                if isinstance(xtime, (int, float)):
                    exit_time = datetime.fromtimestamp(xtime)
                else:
                    exit_time = datetime.fromisoformat(xtime).replace(tzinfo=None) if xtime else None
            except Exception as e:
                import logging
                logging.error(f"Failed to parse time for trade: {e}")
                entry_time, exit_time = None, None
            
            bt_trade = BacktestTrade(
                id=uuid.uuid4().int & ((1 << 63) - 1),  # Bypass SQLite BIGINT autoincrement issue & ensure signed 64-bit fit
                backtest_id=backtest_id,
                symbol=t.get("symbol", run.symbol),
                direction=t.get("direction"),
                entry_price=t.get("entry_price"),
                exit_price=t.get("exit_price"),
                stop_loss=t.get("stop_loss"),
                pnl=t.get("combined_pnl", t.get("pnl", 0)),
                balance_before=t.get("balance_before"),
                balance_after=t.get("balance_after"),
                session=t.get("entry_session", "UNKNOWN"),
                exit_reason=t.get("exit_reason"),
                tp_level_hit=t.get("tp_level_hit") or t.get("tp_level"),
                entry_time=entry_time,
                exit_time=exit_time,
                be_applied=t.get("be_applied", False),
                trail_method=t.get("trail_method"),
                mae_pips=t.get("mae_pips"),
                mfe_pips=t.get("mfe_pips"),
                mae_r=t.get("mae_r"),
                mfe_r=t.get("mfe_r"),
                risk_pips=t.get("risk_pips"),
                confluence_score=t.get("confluence_score"),
                strategy_id=t.get("strategy_id", t.get("strategy", run.strategy_id)),
                chart_data=json.dumps(t.get("chart_data", [])),
                chart_data_h1=json.dumps(t.get("chart_data_h1", [])),
                chart_data_m15=json.dumps(t.get("chart_data_m15", [])),
                chart_data_m5=json.dumps(t.get("chart_data_m5", [])),
                tp1_price=t.get("tp1_price"),
                tp2_price=t.get("tp2_price"),
                tp3_price=t.get("tp3_price"),
                tp4_price=t.get("tp4_price"),
                tp5_price=t.get("tp5_price"),
                pnl_r=t.get("pnl_r"),
                planned_rr=t.get("planned_rr"),
                realized_rr=t.get("realized_rr"),
                smc_data=json.dumps(t.get("smc_data", {})),
                sub_trades=json.dumps(_slim_sub_trades(t.get("sub_trades", [])))
            )
            rows.append(bt_trade)
        return rows

    for bt_trade in await _asyncio.to_thread(_build_trade_rows):
        db.add(bt_trade)
        
    await db.commit()
    return {"status": "ok", "message": "Backtest saved successfully"}


@router.post("/backtests/bulk")
async def get_bulk_backtests(
    req: BulkBacktestRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Return lightweight trade data for multiple backtests at once."""
    result = await db.execute(
        select(BacktestRun)
        .options(selectinload(BacktestRun.trades))
        .where(BacktestRun.id.in_(req.ids), BacktestRun.user_id == current_user.id)
    )
    runs = result.scalars().all()
    
    response = []
    for run in runs:
        params = safe_json_loads(run.params_snapshot, {})
        initial_balance = params.get("initial_balance", 10000.0)
        
        trades_out = []
        for t in run.trades:
            sub_trades = safe_json_loads(t.sub_trades, [])
            trades_out.append({
                "symbol": t.symbol,
                "direction": t.direction,
                "entry_price": t.entry_price,
                "exit_price": t.exit_price,
                "stop_loss": t.stop_loss,
                "pnl": t.pnl,
                "balance_before": t.balance_before,
                "balance_after": t.balance_after,
                "exit_reason": t.exit_reason,
                "tp_level_hit": t.tp_level_hit,
                "entry_time": t.entry_time.isoformat() if t.entry_time else None,
                "exit_time": t.exit_time.isoformat() if t.exit_time else None,
                "session": getattr(t, "session", None) or "UNKNOWN",
                "confluence_score": t.confluence_score,
                "strategy_id": getattr(t, "strategy_id", None) or run.strategy_id,
                "be_applied": t.be_applied,
                "pnl_r": t.pnl_r,
                "realized_rr": t.realized_rr,
                "mae_pips": t.mae_pips,
                "mfe_pips": t.mfe_pips,
                "sub_trades": sub_trades,
            })
            
        response.append({
            "id": run.id,
            "symbol": run.symbol,
            "title": run.title or run.symbol,
            "strategy_id": run.strategy_id,
            "initial_balance": initial_balance,
            # The frontend's summaryEngine needs this to pick the right
            # normaliser for drawdown %, Sharpe/Sortino and Calmar — a run sized
            # off a compounding balance is not comparable to a STATIC one on a
            # fixed-capital denominator.
            "sizing_basis": params.get("sizing_basis") or "STATIC",
            "trades": trades_out
        })
        
    return {"data": response}

def apply_resolved_risk_to_strategy_config(config, resolved: dict) -> None:
    """Mirror a slot's RESOLVED risk onto the config the STRATEGY reads.

    Strategies carry their own guardrails that compare against `config.risk`:
    DriftJumpAlpha blocks a bar when `risk_per_trade_pct` alone would breach its
    `max_daily_risk_pct`, and BoomDriftJump does the same. Both routes used to
    hand the strategy the REQUEST's risk fields while the sizer used the slot's
    resolved config, so a slot that overrode risk was gated on a number it never
    trades with.
    """
    risk = getattr(config, "risk", None)
    if risk is None:
        return
    for key, value in (resolved or {}).items():
        if value is None or not hasattr(risk, key):
            continue
        try:
            setattr(risk, key, value)
        except Exception:  # a dataclass field that rejects this value
            continue


def _is_live_run(state: dict | None) -> bool:
    """True only for a run that is still reporting progress.

    A backtest that dies without writing its state -- a restarted worker, a
    killed process, an exception path that returns early -- leaves
    `status: running` behind, and every later run was then refused with "A
    backtest is already running" until the server restarted. A run that has not
    updated its state in STALE_RUN_SECONDS is treated as gone.
    """
    if not state or state.get("status") != "running":
        return False
    beat = state.get("heartbeat")
    if not beat:
        return True  # pre-heartbeat state: assume it is real
    import time as _t
    return (_t.time() - float(beat)) < STALE_RUN_SECONDS


async def _run_supervised(req, candles, signals, risk_config, owner_engine,
                          candles_m15, candles_m5, candles_h1, user_id,
                          unsupervised: dict) -> dict:
    """The supervised column, and the difference from the unsupervised one.

    ONE bar sequence, ONE signal list. The only thing that changes between the
    two runs is the strategy object handed to the engine, which is what makes
    the comparison a measurement of supervision rather than of two runs.

    An agent that is not registered is REPORTED by name rather than skipped
    silently: only agents with an APPROVED charter are registered, so an
    unknown id means it has not been approved, was rejected, or is suspended -
    and all three are things you want to be told.
    """
    import asyncio

    from backend.backtester.engine import BacktestEngine
    from backend.rl import registry as rlreg
    from backend.strategies.registry import get_strategy, list_strategies

    registered = set(list_strategies())
    supervisors, unavailable = [], []
    for sid in req.supervising_agents:
        if sid not in registered:
            unavailable.append(sid)
            continue
        try:
            sup = get_strategy(sid)(owner_engine.config if hasattr(owner_engine, "config")
                                    else risk_config)
        except rlreg.NotApproved as exc:
            unavailable.append(f"{sid} ({exc})")
            continue
        except Exception as exc:                        # noqa: BLE001
            unavailable.append(f"{sid} ({type(exc).__name__}: {exc})")
            continue
        if not getattr(sup, "SUPERVISES_OTHER_STRATEGIES", False):
            unavailable.append(f"{sid} (not trained as a supervisor)")
            continue
        sup.is_backtesting = True
        supervisors.append(sup)

    if not supervisors:
        return {"available": False, "unavailable": unavailable,
                "note": "no usable supervising agent - only agents with an APPROVED "
                        "charter are registered"}

    def work():
        engine = BacktestEngine(dict(risk_config))
        engine.set_supervisors(supervisors)
        return engine.run(candles, [dict(x) for x in signals], req.initial_balance,
                          candles_m15, candles_m5, owner_engine, None, candles_h1)

    supervised = await asyncio.to_thread(work)

    def summarise(res: dict) -> dict:
        rep = res.get("report")
        groups = res.get("grouped_trades") or []
        from backend.analytics.metrics import compute_trade_metrics
        rs = []
        for g in groups:
            try:
                r = compute_trade_metrics(g).get("realized_rr")
            except Exception:
                r = None
            if r is not None:
                rs.append(float(r))
        return {
            "trades": len(groups),
            "expectancy_r": (sum(rs) / len(rs)) if rs else None,
            "total_pnl": float(res.get("final_balance", 0) - req.initial_balance),
            "win_rate": getattr(rep, "win_rate", None),
            "max_drawdown_pct": getattr(rep, "max_drawdown_pct", None),
            "_rs": rs,
            "_groups": groups,
        }

    base, sup = summarise(unsupervised), summarise(supervised)
    prefix = "RL_SUPERVISOR::"
    closed_early = [r for g, r in zip(sup["_groups"], sup["_rs"])
                    if str(g.get("exit_reason", "")).startswith(prefix)]
    let_run = [r for g, r in zip(sup["_groups"], sup["_rs"])
               if not str(g.get("exit_reason", "")).startswith(prefix)]
    mean = lambda xs: (sum(xs) / len(xs)) if xs else None   # noqa: E731

    for d in (base, sup):
        d.pop("_rs", None)
        d.pop("_groups", None)

    delta = None
    if base["expectancy_r"] is not None and sup["expectancy_r"] is not None:
        delta = sup["expectancy_r"] - base["expectancy_r"]

    return {
        "available": True,
        "agents": [getattr(s, "strategy_id", "?") for s in supervisors],
        "unavailable": unavailable,
        "unsupervised": base,
        "supervised": sup,
        "delta_expectancy_r": delta,
        "delta_pnl": sup["total_pnl"] - base["total_pnl"],
        "closed_early": len(closed_early),
        "mean_r_closed_early": mean(closed_early),
        "mean_r_let_run": mean(let_run),
        # The winner-protection test, inline: if the trades it cut averaged
        # BETTER than the ones it let run, it is cutting winners - the one
        # failure mode a supervisor has, and the one this project has already
        # measured twice.
        "cutting_winners": bool(closed_early and let_run
                                and mean(closed_early) > mean(let_run)),
        "measurable": len(closed_early) >= 100,
        "note": ("Both columns come from the same bars and the same signal list; "
                 "only the strategy object differs. Fewer than 100 supervised "
                 "exits is not a measurement."),
    }


def build_merged_risk_config(req: "BacktestRequest") -> dict[str, Any]:
    """The risk config a single-symbol Backtester run hands the engine.

    Module-level so a headless run (scripts/run_app_backtest.py) builds exactly
    what this route builds. A second hand-copied version would drift, and the
    whole point of that script is that its numbers match the Backtester page."""
    merged_risk_config = {
        "risk_per_trade_pct": req.risk_per_trade_pct,
        "min_rr": req.min_rr,
        "tp_count": req.tp_count,
        "tp1_rr": req.tp1_rr,
        "tp2_rr": req.tp2_rr,
        "tp3_rr": req.tp3_rr,
        "tp4_rr": req.tp4_rr,
        "tp5_rr": req.tp5_rr,
        "tp_splits": req.tp_splits,
        "be_trigger_rr": req.be_trigger_rr,
        "be_buffer_pips": req.be_buffer_pips,
        "be_buffer_atr_mult": getattr(req, "be_buffer_atr_mult", 0.0) if hasattr(req, "be_buffer_atr_mult") else req.risk_config.get("be_buffer_atr_mult", 0.0),
        "trail_method_tp2": req.trail_method_tp2,
        "trail_method_tp3": req.trail_method_tp3,
        "trail_method_tp4": req.trail_method_tp4,
        "trail_method_tp5": req.trail_method_tp5,
        "atr_trail_multiplier": req.atr_trail_multiplier,
        "trail_pips": req.trail_pips,
        "session_filter_enabled": req.session_filter_enabled,
        "multi_position_mode": req.tp_count > 1,
        "max_daily_drawdown_pct": req.max_daily_drawdown_pct,
        "max_weekly_drawdown_pct": req.max_weekly_drawdown_pct,
        "max_concurrent_positions": req.max_concurrent_positions,
        "max_positions_per_symbol": req.max_positions_per_symbol,
        "max_daily_trades": req.max_daily_trades,
        "target_profit_enabled": req.target_profit_enabled,
        "max_daily_profit": req.max_daily_profit,
        "max_weekly_profit": req.max_weekly_profit,
        "manual_bias_overrides": req.manual_bias_overrides,
        "prop_firm": req.prop_firm,
        "max_risk_hard_cap_pct": req.max_risk_hard_cap_pct,
        # Simulation costs and wick simulation.
        # None values are passed through deliberately: the engine reads
        # them as "unset" and sources the value from broker data
        # (live MT5 -> asset-class default). Explicit numbers still win.
        "slippage_pips": req.slippage_pips,
        "commission_per_lot": req.commission_per_lot,
        "spread_pips": req.spread_pips,
        "swap_long_per_lot_per_day": req.swap_long_per_lot_per_day,
        "swap_short_per_lot_per_day": req.swap_short_per_lot_per_day,
        "stops_level_pips": req.stops_level_pips,
        "simulate_wicks": req.simulate_wicks,
        # None means "use what Settings has saved" — the request only overrides.
        "stop_fill_model": req.stop_fill_model,
        "stop_fill_seed": req.stop_fill_seed,
        "vol_target_annual_pct": req.vol_target_annual_pct,
        "vol_target_lookback_bars": req.vol_target_lookback_bars,
        "vol_target_min_scale": req.vol_target_min_scale,
        "vol_target_max_scale": req.vol_target_max_scale,
        # Strategy attribution: signal dicts carry no strategy_id, so the
        # engine falls back to this when stamping trades (was "UNKNOWN"
        # on every saved grouped_trade).
        "strategy_id": req.strategy_id,
        # [2.15] Per-strategy TP1 RR override — see DriftJumpAlphaParams.tp1_rr_override.
        # [17.1] Single-symbol runs resolve through the same slot map as
        # live, so a backtest and a live trade on the same symbol+strategy
        # read their target from identical code.
        # [18.3] Measured defaults seeded first; the request's own
        # tp1_rr wins, so the UI still controls the run.
        "tp1_rr_overrides_by_slot": {
            **get_slot_tp1_rr_defaults(),
            f"{req.symbol.upper()}|{req.strategy_id}": req.tp1_rr,
        },
        "tp_count_overrides_by_slot": {
            f"{req.symbol.upper()}|{req.strategy_id}": req.tp_count
        },
        "tp1_rr_overrides_by_strategy": (
            {req.strategy_id: req.strategy_params["tp1_rr_override"]}
            if req.strategy_params.get("tp1_rr_override") is not None else {}
        ),
        # [Phase 2 sizing-truth] only merged when explicitly set — None
        # left out entirely so risk/engine.py's own None-means-default
        # resolution (matching RiskParams) is what actually applies.
        **{
            k: v for k, v in {
                "max_margin_utilisation_pct": req.max_margin_utilisation_pct,
                "min_deployable_risk_pct": req.min_deployable_risk_pct,
                "min_stop_spread_multiple": req.min_stop_spread_multiple,
                "confluence_risk_tiers": req.confluence_risk_tiers,
                "reject_below_confluence": req.reject_below_confluence,
                "post_split_risk_tolerance_pct": req.post_split_risk_tolerance_pct,
                "exit_slippage_pips": req.exit_slippage_pips,
                "open_risk_weight": req.open_risk_weight,
                "allow_pyramiding": req.allow_pyramiding,
                "min_bars_between_entries": req.min_bars_between_entries,
                "max_account_leverage": req.max_account_leverage,
                "min_sl_pips": req.min_sl_pips,
                "sizing_basis": req.sizing_basis,
                "be_spread_multiple": req.be_spread_multiple,
                "trail_require_be_first": req.trail_require_be_first,
                "be_mode": req.be_mode,
                "be_trigger_tp_level": req.be_trigger_tp_level,
                "trail_method_tp1": req.trail_method_tp1,
                "trail_mode": req.trail_mode,
                "trail_trigger_rr": req.trail_trigger_rr,
                "trail_trigger_tp_level": req.trail_trigger_tp_level,
                "tp_volume_pcts": req.tp_volume_pcts,
                "max_cluster_risk_pct": req.max_cluster_risk_pct,
                "max_net_direction_risk_pct": req.max_net_direction_risk_pct,
                "symbol_cluster_overrides": req.symbol_cluster_overrides,
                "strategy_risk_budget_pct": req.strategy_risk_budget_pct,
            }.items() if v is not None
        },
        **req.risk_config,
    }

    # ── Per-strategy exit defaults ────────────────────────────────
    # Trailing / break-even used to be one global setting for all seven
    # strategies. Measurement says that cannot be right: the 15-cell
    # trailing sweep improved 10 cells and made 5 WORSE, with nearly all
    # the gain in NYOpenRetest (+1,765 PnL) while DriftJumpAlpha lost
    # 1,299 on Crash 1000. So the unit is the strategy.
    #
    # Applied only where the request left the field unset, so anything
    # the user explicitly chose still wins.
    from backend.strategies.strategy_defaults import (
        get_strategy_defaults, get_strategy_evidence,
    )
    _sdefaults = get_strategy_defaults(req.strategy_id)
    _applied = strategy_defaults_to_apply(req, _sdefaults)
    merged_risk_config.update(_applied)
    if _applied:
        logger.info(
            f"[BACKTEST] Applied {req.strategy_id} exit defaults: {_applied} "
            f"| {get_strategy_evidence(req.strategy_id)}"
        )
    merged_risk_config["_strategy_defaults_applied"] = _applied
    from backend.strategies.strategy_defaults import measured_min_rr_by_strategy
    merged_risk_config["min_rr_by_strategy"] = measured_min_rr_by_strategy([req.strategy_id])
    # [per-slot] A slot profile wins over the flat request fields, through the
    # resolver every path shares.
    _slot_over = dict(getattr(req, "slot_risk", None) or {})
    if _slot_over:
        from backend.risk.slot_book import resolve_slot_risk_config
        merged_risk_config = resolve_slot_risk_config(
            merged_risk_config, req.strategy_id, overrides=_slot_over,
            use_strategy_exit_defaults=getattr(req, "use_strategy_exit_defaults", True),
        )
    return merged_risk_config
