"""
backend/backtester/portfolio_report_run.py

Gathers the trades of a combined portfolio for the Portfolio Report page, then builds the report
(backend/backtester/portfolio_report.py). Three kinds of source, any mix:

  current slots      every ENABLED slot in the user's saved Settings, run now through the Backtester's own
                     portfolio route (so the result is exactly what Settings -> Run backtest gives, and it also
                     becomes the Backtester page's latest result)
  saved backtests    trades of portfolio / single backtests already saved in the Backtester
  copy channels      the copy-trading replay (backend.copytrade.backtest) of each chosen channel with its own copy
                     rules, on this terminal's bars: M1 where MT5 still has them, M5 before that. Messages are the
                     copier's own store plus the channel's Telegram history fetched through the app's Telegram
                     session, exactly as the Copy Trading page's backtest does
  news trading       every past release in the period with News Trading's saved settings (backend.news.sim): one
                     trade per release and instrument, R = its result / its worst case at the base lot
  scalping bot       the Scalping Bot on this terminal's ticks (backend.scalper.sim), at most the last 120 days of the
                     period: one trade per position, R = its result / its initial-stop loss. With News Trading in the
                     same report it stands aside around each release, as it does live on the shared news account

Every source keeps the risk % it is set to trade at ("as set" sizing); the report adds the other sizings.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from backend.utils.logger import get_logger

logger = get_logger(__name__)
UTC = timezone.utc
REPORT_DIR = Path("data/portfolio_reports")

# frontend/src/pages/Backtester.jsx LIVE_RISK_PASSTHROUGH: saved risk keys the portfolio request has no field for
PASSTHROUGH = [
    "trail_activation_rr", "atr_trail_multiplier_tp1", "atr_trail_multiplier_tp2", "atr_trail_multiplier_tp3",
    "atr_trail_multiplier_tp4", "atr_trail_multiplier_tp5", "trail_pct", "trail_step_pips", "trail_structure_bars",
    "min_stop_cost_multiple", "max_margin_utilisation_pct", "min_deployable_risk_pct", "min_stop_spread_multiple",
    "confluence_risk_tiers", "reject_below_confluence", "post_split_risk_tolerance_pct", "exit_slippage_pips",
    "open_risk_weight", "be_spread_multiple", "trail_require_be_first", "be_trigger_tp_level", "trail_trigger_tp_level",
    "tp_volume_pcts", "max_cluster_risk_pct", "max_net_direction_risk_pct", "symbol_cluster_overrides",
    "strategy_risk_budget_pct", "vol_target_annual_pct", "vol_target_lookback_bars", "vol_target_min_scale",
    "vol_target_max_scale"]

Progress = Callable[[str, float], Awaitable[None] | None]
FLOOR: dict[str, bool] = {}          # source -> trades the minimum lot when its size rounds below it (from the last run)


def _ep(x) -> float | None:
    if x is None:
        return None
    if isinstance(x, datetime):
        return (x if x.tzinfo else x.replace(tzinfo=UTC)).timestamp()
    if isinstance(x, (int, float)):
        return float(x) / (1000 if x > 1e11 else 1)
    try:
        d = datetime.fromisoformat(str(x).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=UTC)).timestamp()


async def _note(progress: Progress | None, msg: str, pct: float) -> None:
    logger.info(f"[PF-REPORT] {msg}")
    if progress:
        r = progress(msg, pct)
        if asyncio.iscoroutine(r):
            await r


# ── strategies ──────────────────────────────────────────────────────────────
async def _saved_config(user_id: str):
    from sqlalchemy import select

    from backend.core.config_schema import UserConfigV2
    from backend.data.database import async_session
    from backend.data.models import UserConfigModel

    async with async_session() as s:
        row = (await s.execute(select(UserConfigModel).where(UserConfigModel.user_id == user_id))).scalars().first()
    if not row or not row.config_json:
        return None, {}
    raw = json.loads(row.config_json)
    return UserConfigV2.from_dict(json.loads(row.config_json)), raw.get("risk") or {}


async def strategies_from_settings(user, start: datetime, end: datetime, balance: float,
                                   progress: Progress | None = None) -> tuple[list[dict], dict[str, float], dict]:
    """Every enabled slot, through the Backtester's portfolio route. Returns trades, risk % per source, a summary."""
    import backend.api.routes.backtest as bt
    from backend.risk.slot_book import slot_overrides_from

    cfg, _raw_risk = await _saved_config(user.id)
    if cfg is None:
        raise RuntimeError("no saved Settings for this account")
    slots = [sl for sl in (cfg.instrument_slots or []) if sl.enabled]
    if not slots:
        return [], {}, {"slots": 0}
    risk = dataclasses.asdict(cfg.risk)
    fields = bt.PortfolioBacktestRequest.model_fields
    kw = {k: v for k, v in risk.items() if k in fields and v is not None}
    if isinstance(kw.get("tp_splits"), (list, tuple)):
        kw["tp_splits"] = ",".join(str(x) for x in kw["tp_splits"])
    for k in list(kw):
        try:
            bt.PortfolioBacktestRequest.model_validate({"symbols": [], k: kw[k]})
        except Exception:  # noqa: BLE001 - a saved value the request types differently stays at the request's default
            kw.pop(k)
    rows = []
    risk_of: dict[str, float] = {}
    for sl in slots:
        over = slot_overrides_from(sl)
        rows.append({"symbol": sl.symbol, "strategy_id": sl.strategy_id, "slot_id": sl.slot_id,
                     "strategy_params": dict(sl.strategy_params_override or {}),
                     "use_measured_params": bool(sl.use_measured_params), "tp1_rr": sl.tp1_rr, "tp_count": sl.tp_count,
                     "risk": over})
        risk_of[f"{sl.strategy_id} | {sl.symbol}"] = float(over.get("risk_per_trade_pct") or risk["risk_per_trade_pct"])
        FLOOR[f"{sl.strategy_id} | {sl.symbol}"] = bool(over.get("min_lot_floor", risk.get("min_lot_floor", False)))
    req = bt.PortfolioBacktestRequest(**{**kw, "symbols": rows, "start_date": start.strftime("%Y-%m-%dT%H:%M:%S"),
                                         "end_date": end.strftime("%Y-%m-%dT%H:%M:%S"), "initial_balance": balance,
                                         "replay_enabled": False,
                                         "use_strategy_exit_defaults": bool(risk.get("use_strategy_exit_defaults", True)),
                                         "risk_config": {k: risk[k] for k in PASSTHROUGH if risk.get(k) is not None}})

    class _Tasks:
        def __init__(self):
            self.tasks = []

        def add_task(self, fn, *a, **k):
            self.tasks.append((fn, a, k))

    tasks = _Tasks()
    await _note(progress, f"Running the {len(rows)} enabled strategy slots through the portfolio backtester", 0.05)
    await bt.run_portfolio_backtest_endpoint(req, tasks, current_user=user)
    for fn, a, k in tasks.tasks:
        await fn(*a, **k)
    st = bt.USER_BACKTEST_STATE.get(user.id) or {}      # get_backtest_status() returns no result; the state does
    res = st.get("result") or {}
    if (st or {}).get("status") != "complete" or not res:
        raise RuntimeError(f"the strategy backtest did not finish: {st.get('status')} "
                           f"{str(st.get('error') or st.get('message') or '')[:300]}")
    out = []
    for t in res.get("grouped_trades") or res.get("trades") or []:
        r = t.get("pnl_r")
        if r is None:
            r = t.get("realized_rr") or 0.0
        ti = _ep(t.get("entry_time_iso") or t.get("entry_time"))
        if ti is None:
            continue
        g = lambda *ks, t=t: next((t.get(k) for k in ks if t.get(k) is not None), None)  # noqa: E731
        out.append({"src": f"{t.get('strategy_id')} | {t.get('symbol')}", "kind": "Strategy", "t_in": ti,
                    "t_out": _ep(t.get("exit_time_iso") or t.get("exit_time")) or ti, "r": float(r or 0),
                    "side": t.get("direction") or t.get("side"), "symbol": t.get("symbol"), "exit": t.get("exit_reason"),
                    # for broker-accurate sizing (backend/backtester/portfolio_money.py)
                    "entry": g("entry_price", "entry"), "sl": g("initial_stop_loss", "stop_loss", "sl"),
                    "exit_px": g("exit_price")})
    rep = res.get("report") or {}
    return out, risk_of, {"slots": len(rows), "engine_trades": len(out), "engine_win_rate": rep.get("win_rate"),
                          "engine_profit_factor": rep.get("profit_factor"), "backtest_id": res.get("backtest_id")}


async def strategies_from_saved(user_id: str, ids: list[str]) -> tuple[list[dict], dict[str, float], list[dict]]:
    """Trades of backtests already saved in the Backtester, each at the risk % it was run with."""
    from sqlalchemy import select

    from backend.data.database import async_session
    from backend.data.models import BacktestRun, BacktestTrade

    out, risk_of, runs = [], {}, []
    async with async_session() as s:
        for br in (await s.execute(select(BacktestRun).where(BacktestRun.user_id == user_id,
                                                              BacktestRun.id.in_(ids)))).scalars():
            snap = json.loads(br.params_snapshot or "{}")
            acct = float(snap.get("risk_per_trade_pct") or 1.0)
            per_row = {f"{x.get('strategy_id')} | {x.get('symbol')}": float((x.get("risk") or {}).get("risk_per_trade_pct") or acct)
                       for x in snap.get("symbols") or []}
            n = 0
            for t in (await s.execute(select(BacktestTrade).where(BacktestTrade.backtest_id == br.id))).scalars():
                if t.pnl_r is None or not t.entry_time:
                    continue
                src = f"{t.strategy_id or br.strategy_id} | {t.symbol or br.symbol}"
                risk_of.setdefault(src, per_row.get(src, acct))
                out.append({"src": src, "kind": "Strategy", "t_in": _ep(t.entry_time), "t_out": _ep(t.exit_time or t.entry_time),
                            "r": float(t.pnl_r), "side": t.direction, "symbol": t.symbol, "exit": t.exit_reason})
                n += 1
            runs.append({"id": br.id, "title": br.title or f"{br.strategy_id} {br.symbol}", "trades": n})
    return out, risk_of, runs


# ── copy channels ───────────────────────────────────────────────────────────
async def load_bars(symbol: str, start: datetime) -> dict | None:
    """M1 where this terminal still has it, M5 before that (MT5 keeps ~100,000 bars of each: M1 reaches back
    ~10 weeks, M5 about a year). The replay walks bars in time order, so the two join without a seam."""
    from backend.copytrade.backtest import _mt5, load_m1
    from backend.mt5.executor import run_mt5

    m1 = await load_m1(symbol, start)
    first_m1 = m1["time"][0] if m1 and m1["time"] else None
    if first_m1 and first_m1 <= start.timestamp() + 86400:
        return m1
    mt5 = await _mt5()
    out: dict[str, Any] = {"time": [], "open": [], "high": [], "low": [], "close": []}
    a = start
    stop = datetime.fromtimestamp(first_m1, UTC) if first_m1 else datetime.now(UTC) + timedelta(hours=3)
    while a < stop:
        b = min(a + timedelta(days=20), stop)
        r = await run_mt5(mt5.copy_rates_range, symbol, mt5.TIMEFRAME_M5, a, b)
        for x in (r if r is not None else ()):
            t = int(x["time"])
            if (out["time"] and t <= out["time"][-1]) or (first_m1 and t >= first_m1):
                continue
            for k in ("open", "high", "low", "close"):
                out[k].append(float(x[k]))
            out["time"].append(t)
        a = b
        await asyncio.sleep(0.05)
    if m1 and m1["time"]:
        for k in ("time", "open", "high", "low", "close"):
            out[k] += m1[k]
    out["m5_until"] = first_m1
    return out if out["time"] else None


async def channels(user_id: str, channel_ids: list[int] | None, start: datetime,
                   progress: Progress | None = None) -> tuple[list[dict], dict[str, float], list[dict]]:
    """The chosen channels (None = every enabled one), each replayed with its own copy rules."""
    from sqlalchemy import select

    from backend.copytrade import backtest as ctbt
    from backend.copytrade import mt5ops
    from backend.copytrade.models import CopyTradeChannel, CopyTradeSettings
    from backend.copytrade.replay import replay
    from backend.copytrade.rules import merge_rules, resolve_symbol
    from backend.data.database import async_session

    async with async_session() as s:
        st = await s.get(CopyTradeSettings, user_id)
        q = select(CopyTradeChannel).where(CopyTradeChannel.user_id == user_id)
        chans = [c for c in (await s.execute(q)).scalars()
                 if (c.id in channel_ids if channel_ids else c.enabled)]
    names = await mt5ops.available_symbols()
    bars, spreads = {}, {}
    trades, risk_of, info = [], {}, []
    days = max(1, min(ctbt.MAX_DAYS, (datetime.now(UTC) - start).days + 2))
    for i, ch in enumerate(chans):
        title = ch.title or str(ch.chat_id)
        await _note(progress, f"Copy channel {i + 1}/{len(chans)}: {title}", 0.55 + 0.35 * i / max(1, len(chans)))
        rules = merge_rules(st.rules if st else None, ch.rules)
        cfg = ctbt.settings_from_rules(rules)
        hist: list[dict] = []
        try:
            h = await ctbt.channel_history(user_id, ch.chat_id, days)
            hist = h.get("messages") or []
        except Exception as e:  # noqa: BLE001 - Telegram not connected: the copier's own store still counts
            logger.warning(f"[PF-REPORT] {title}: Telegram history unavailable ({e}); stored messages only")
        # as the live copier saw them: first versions, corrections inside the edit window at their own time
        seen, seen_counts = ctbt.as_seen_live(hist, await ctbt.store_rows_for(ch.id, start),
                                              float(rules.get("edit_window_minutes") or 60))
        allm = [m for m in seen if datetime.fromisoformat(m["date"]) >= start]
        sigs = ctbt.messages_to_signals(allm, cfg["only_admins"], cfg["follow"], cfg.get("skip_links", True))
        src = f"COPY | {title}"
        risk_of[src] = float(rules.get("risk_pct") or 0)
        status: dict[str, int] = {}
        syms = []
        for x in sigs:
            sym = resolve_symbol(str(x.symbol).upper(), names, rules) or None
            if sym and sym not in bars:
                bars[sym] = await load_bars(sym, start - timedelta(days=1))
                spreads[sym] = await ctbt.spread_price(sym) if bars[sym] else 0.0
            syms.append(sym)

        def _replay_all(sigs=sigs, syms=syms, cfg=cfg, src=src):
            # CPU only: on a worker thread, so the API's event loop (and the live bot in it) keeps running
            out, st_ = [], {}
            for x, sym in zip(sigs, syms):
                b = bars.get(sym) if sym else None
                r = replay(x, b, cfg["sl_fraction"], cfg["scheme"], cfg["be_after_tp1"], spreads.get(sym, 0.0),
                           cfg["chase_rule"], cfg["tol_pct"], cfg["skip_if_tp1_passed"], **ctbt._exit_kw(cfg)) \
                    if b else ctbt.Result("NO_DATA")
                st_[r.status] = st_.get(r.status, 0) + 1
                if r.status == "FILLED" and r.fill_t and r.exit_t:
                    w = [float(v) for v in (getattr(r, "weights", None) or [])]
                    lr = [float(v) for v in (getattr(r, "leg_r", None) or [])]
                    lf = list(getattr(r, "leg_filled", None) or [True] * len(w))
                    out.append({"src": src, "kind": "Copy channel", "t_in": float(r.fill_t), "t_out": float(r.exit_t),
                                "r": float(r.r_split), "side": x.side, "symbol": sym, "exit": r.exit_reason,
                                "entry": getattr(r, "entry", None), "risk_px": float(getattr(r, "risk_px", 0) or 0),
                                "legs": [[wi, ri, bool(lf[i]) if i < len(lf) else True] for i, (wi, ri) in enumerate(zip(w, lr))]
                                if w and len(w) == len(lr) else None})
            return out, st_

        got, status = await asyncio.to_thread(_replay_all)
        trades += got
        n = len(got)
        info.append({"title": title, "src": src, "min_lot_floor": bool(rules.get("min_lot_floor", True)),
                     "max_legs": rules.get("max_legs"), "split_weights": rules.get("split_weights"),
                     "risk_pct": risk_of[src], "messages": len(allm), "signals": len(sigs), "trades": n,
                     "status": status, "first_message": allm[0]["date"][:10] if allm else None,
                     "as_seen_live": seen_counts})
    return trades, risk_of, info


# ── news trading and the scalping bot ────────────────────────────────────────
async def news_and_scalper(user_id: str, start: datetime, end: datetime, balance: float, news: bool, scalper: bool,
                           scalper_lot: float | None = None, news_risk_pct: float | None = None,
                           progress: Progress | None = None) -> tuple[list[dict], dict[str, float], dict]:
    from backend.news import rules as NR
    from backend.news.models import NewsSettings
    from backend.scalper import backtest as SB, rules as SR, sim as ssim
    from backend.scalper.models import ScalperSettings
    from backend.data.database import async_session

    async with async_session() as s:
        nrow = await s.get(NewsSettings, user_id)
        srow = await s.get(ScalperSettings, user_id)
    nrules = NR.merge(nrow.rules if nrow else {})
    if news_risk_pct:
        nrules = dict(nrules, sizing="risk", risk_pct=float(news_risk_pct))
    trades, risk_of, info = [], {}, {}

    def note(msg, pct):
        if progress:
            r = progress(msg, pct)
            if asyncio.iscoroutine(r):
                asyncio.ensure_future(r)
    releases: list[dict] = []
    if news:
        releases = await SB.news_releases(nrules, start, end, balance, lambda m, p: note(m, 0.4 + 0.1 * p))
    if news:
        from backend.news import backtest as NB
        n_inst = max(1, len(NR.enabled_instruments(nrules)))
        for rel in releases:
            for part in rel["parts"]:
                inst, spec = part["_inst"], part["_spec"]
                lots = NR.lots(inst, part["base"], spec["vol_min"], spec["vol_step"], spec["vol_max"])
                worst = NR.worst_case_per_side(inst, lots, spec["contract"])
                if worst <= 0:
                    continue
                src = f"NEWS | {part['symbol']}"
                risk_of[src] = (float(nrules["risk_pct"]) / n_inst if nrules["sizing"] == "risk"
                                else round(worst / balance * 100, 3))
                trades.append({"src": src, "kind": "News", "t_in": rel["time"] - rel["lead"],
                               "t_out": max(part["t_end"] or rel["t_end"], rel["time"] - rel["lead"] + 1),
                               "r": part["pnl"] / worst, "symbol": part["symbol"], "side": "",
                               "exit": f"{rel['kind']} {part.get('ended') or 'flat time'}"})
        info["news"] = {"releases": len(releases), "sizing": nrules["sizing"], "risk_pct": nrules.get("risk_pct"),
                        "instruments": [i["symbol"] for i in NR.enabled_instruments(nrules)]}
        _ = NB
    if scalper:
        srules = SR.merge(srow.rules if srow else {})
        lot = float(scalper_lot or srules["lot"])
        s_start = max(start, end - timedelta(days=120))
        tk = await SB.ticks(srules["symbol"], s_start, end, SB.thr_for(srules), lambda m, p: note(m, 0.5 + 0.1 * p))
        if tk is not None and len(tk[0]) > 10:
            from backend.news import backtest as NB
            spec = await NB.spec_of(srules["symbol"])
            contract = float(spec.get("contract") or 100.0)
            pauses = SB.pauses_for(releases) if news else SB.calendar_pauses(srules, s_start, end)
            res = await asyncio.to_thread(ssim.simulate, tk[0], tk[1], tk[2], srules, balance, contract, 0.05, pauses, lot)
            unit = lot * contract * float(srules["initial_sl"])
            src = f"SCALPER | {srules['symbol']}"
            risk_of[src] = round(unit / balance * 100, 3)
            for tr in res["trades"]:
                trades.append({"src": src, "kind": "Scalper", "t_in": tr[0], "t_out": max(tr[1], tr[0] + 1),
                               "r": tr[5] / unit, "symbol": srules["symbol"], "side": "BUY" if tr[2] == 0 else "SELL",
                               "exit": tr[6]})
            info["scalper"] = {"from": s_start.strftime("%Y-%m-%d"), "lot": lot, "positions": len(res["trades"]),
                               "stands_aside_for_news": bool(news), "blown": res["blown_at"] is not None}
        else:
            info["scalper"] = {"error": f"no {srules['symbol']} ticks for {s_start:%Y-%m-%d} - {end:%Y-%m-%d} on this terminal"}
    return trades, risk_of, info


# ── money ───────────────────────────────────────────────────────────────────
async def symbol_specs(symbols: list[str]) -> dict[str, dict]:
    """Lot rules and tick value per symbol from this terminal (what portfolio_money sizes with)."""
    out: dict[str, dict] = {}
    try:
        import MetaTrader5 as mt5

        from backend.mt5.executor import run_mt5
    except ImportError:
        return out
    for sym in symbols:
        try:
            i = await run_mt5(mt5.symbol_info, sym)
        except Exception:  # noqa: BLE001
            i = None
        if i is None:
            continue
        out[sym] = {"tick_size": float(i.trade_tick_size or i.point), "tick_value": float(i.trade_tick_value),
                    "volume_min": float(i.volume_min), "volume_step": float(i.volume_step), "volume_max": float(i.volume_max),
                    "contract": float(getattr(i, "trade_contract_size", 0) or 0)}
    return out


def money_from_inputs(rep: dict, scale: float = 0.1, overrides: dict | None = None, exclude: list | None = None,
                      floor: bool | None = None) -> dict:
    """The money section from a report's saved inputs: re-priced without re-running any backtest."""
    from backend.backtester.portfolio_money import build

    mi = rep.get("money_inputs") or {}
    floor_of = dict(mi.get("floor_of") or {})
    if floor is not None:
        floor_of = {k: bool(floor) for k in set(floor_of) | set(mi.get("risk_of") or {})}
    start = datetime.fromisoformat(rep["start"]).replace(tzinfo=UTC)
    end = datetime.fromisoformat(str(rep["end"])[:10]).replace(tzinfo=UTC)
    m = build(mi.get("trades") or [], mi.get("risk_of") or {}, mi.get("specs") or {}, float(rep["balance"]), start, end,
              floor_of, set(mi.get("notional") or []), scale, overrides, exclude)
    m["floor_forced"] = floor
    return m


# ── the whole run ───────────────────────────────────────────────────────────
async def run(user, start: datetime, end: datetime, balance: float = 10000.0, target_dd: float = 20.0,
              include_slots: bool = True, strategy_backtest_ids: list[str] | None = None,
              channel_ids: list[int] | None = None, include_channels: bool = True, title: str = "",
              progress: Progress | None = None, scale: float = 0.1, include_news: bool = False,
              include_scalper: bool = False, scalper_lot: float | None = None,
              news_risk_pct: float | None = None) -> dict:
    from backend.backtester.portfolio_report import build_report

    trades, risk_of, notes, meta = [], {}, [], {"channels": [], "saved_backtests": [], "slots": None}
    if include_slots:
        t, r, summ = await strategies_from_settings(user, start, end, balance, progress)
        trades += t
        risk_of.update(r)
        meta["slots"] = summ
        notes.append(f"Strategies: the Backtester's portfolio route with the {summ.get('slots', 0)} enabled slots exactly as "
                     "saved in Settings and the account's saved risk settings.")
    if strategy_backtest_ids:
        t, r, runs = await strategies_from_saved(user.id, strategy_backtest_ids)
        trades += t
        for k, v in r.items():
            risk_of.setdefault(k, v)
        meta["saved_backtests"] = runs
        notes.append("Saved backtests: " + ", ".join(f"{x['title']} ({x['trades']} trades)" for x in runs) + ".")
    if include_channels:
        await _note(progress, "Replaying the copy channels", 0.55)
        t, r, info = await channels(user.id, channel_ids, start, progress)
        trades += t
        risk_of.update(r)
        meta["channels"] = info
        if info:
            notes.append("Copy channels: the copy-trading replay with each channel's own copy rules, provider follow-ups "
                         "applied when posted; M1 bars where the terminal still has them, M5 before that. History starts at "
                         + ", ".join(f"{c['title']} {c['first_message'] or '-'}" for c in info) + ".")
    if include_news or include_scalper:
        await _note(progress, "News trading and the scalping bot", 0.9)
        t, r, info = await news_and_scalper(user.id, start, end, balance, include_news, include_scalper, scalper_lot,
                                            news_risk_pct, progress)
        trades += t
        risk_of.update(r)
        meta["news_scalper"] = info
        if info.get("news"):
            x = info["news"]
            notes.append(f"News trading: {x['releases']} past releases in the period on {', '.join(x['instruments'])}, "
                         f"News Trading's saved settings ({x['sizing']} sizing); one trade per release and instrument, "
                         "R = its result / its worst case at the base lot.")
        if info.get("scalper"):
            x = info["scalper"]
            notes.append(f"Scalping bot: {x.get('error') or str(x['positions']) + ' positions from ' + x['from'] + ' (at most the last 120 days), lot ' + str(x['lot'])}"
                         + ("; it stands aside around every release as it does live on the shared news account." if x.get("stands_aside_for_news") else "."))
    notes.append("Sizing: N = each source's risk % of the STARTING balance (no compounding); A = the same % of the running "
                 "balance (compounding); B = balanced by inverse volatility to the target worst fall; C = B with the "
                 "profitable sources only (after the fact); D = B's sizing fixed on the first half, then unchanged.")
    await _note(progress, "Building the report", 0.93)
    rep = await asyncio.to_thread(build_report, trades, risk_of, balance, start, end, target_dd, None, notes)
    # money, sized as the broker would (lot steps, minimum lot, maximum lot, per-leg copy sizing)
    specs = await symbol_specs(sorted({t.get("symbol") for t in trades if t.get("symbol")}))
    floor_of = {**{k: v for k, v in FLOOR.items() if k in risk_of},
                **{c["src"]: c.get("min_lot_floor", True) for c in meta["channels"] if c.get("src")}}
    notional = sorted(s for s in risk_of if "DipBuy" in s)
    rep["money_inputs"] = {"trades": [{k: t.get(k) for k in ("src", "kind", "t_in", "t_out", "r", "side", "symbol",
                                                             "entry", "sl", "exit_px", "risk_px", "legs")} for t in trades],
                           "risk_of": risk_of, "specs": specs, "floor_of": floor_of, "notional": notional}
    rep["money"] = await asyncio.to_thread(money_from_inputs, rep, scale)
    rep["title"] = title or f"Portfolio backtest {start:%d %b %Y} - {end:%d %b %Y}"
    rep["meta"] = meta
    rep["created_at"] = datetime.now(UTC).isoformat()
    return rep


def save(user_id: str, rep: dict) -> str:
    import uuid

    rid = uuid.uuid4().hex[:12]
    d = REPORT_DIR / str(user_id)
    d.mkdir(parents=True, exist_ok=True)
    rep["id"] = rid
    (d / f"{rid}.json").write_text(json.dumps(rep, default=str))
    return rid


def load(user_id: str, rid: str) -> dict | None:
    if not rid.isalnum():
        return None
    p = REPORT_DIR / str(user_id) / f"{rid}.json"
    return json.loads(p.read_text()) if p.exists() else None


def listing(user_id: str) -> list[dict]:
    d = REPORT_DIR / str(user_id)
    out = []
    for p in sorted(d.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True) if d.exists() else []:
        try:
            r = json.loads(p.read_text())
        except ValueError:
            continue
        v = r.get("versions") or {}
        head = (v.get("N") or v.get("A") or {}).get("metrics") or {}
        out.append({"id": r.get("id") or p.stem, "title": r.get("title"), "created_at": r.get("created_at"),
                    "start": r.get("start"), "end": r.get("end"), "trades": (r.get("all") or {}).get("trades"),
                    "net_r": (r.get("all") or {}).get("net_r"), "sources": len(r.get("sources") or []),
                    "return_n": head.get("return_pct"), "max_dd_n": head.get("max_dd_pct")})
    return out


def delete(user_id: str, rid: str) -> bool:
    if not rid.isalnum():
        return False
    p = REPORT_DIR / str(user_id) / f"{rid}.json"
    if p.exists():
        p.unlink()
        return True
    return False
