"""
scripts/port_full.py - ONE portfolio: every enabled strategy slot and every enabled copy-trading channel,
from a start date to now, on the app's own saved settings. Read-only except --save (a Backtester run).

    scripts/r.sh demo port_full.py --inputs /tmp/port_in_live.json /tmp/port_in_demo.json \
        --from 2026-10-01 --out /tmp/port_full.json [--save "title"]

Inputs come from scripts/port_inputs.py. The FIRST input's settings win (live); slots and channels are the union,
channel messages are merged by message id, and each channel is also replayed with the other inputs' rules.

  strategies  the Backtester's portfolio route, in this process, with the saved account risk block (the effective
              RiskParams, defaults included), every enabled slot with its own risk / measured params, and the
              Backtester's live-risk passthrough keys - what Settings -> Run backtest would send.
  channels    the copy-trading backtest's replay (backend.copytrade.backtest), each channel with its effective
              copy rules, on this terminal's M1 bars; provider follow-ups applied at their time.
  portfolio   all trades in time order on ONE balance: risk fixed at entry as % of the balance then, P&L at exit.
              A  as set in the app: each source at its own risk %
              B  balanced: risk per source in inverse proportion to the volatility of its daily R, scaled so the
                 combined worst drawdown is --target-dd %
              C  as B, sources that made money over the period only (chosen after the fact - optimistic)
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import math
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
UTC = timezone.utc

# frontend/src/pages/Backtester.jsx LIVE_RISK_PASSTHROUGH
PASSTHROUGH = [
    "trail_activation_rr", "atr_trail_multiplier_tp1", "atr_trail_multiplier_tp2",
    "atr_trail_multiplier_tp3", "atr_trail_multiplier_tp4", "atr_trail_multiplier_tp5",
    "trail_pct", "trail_step_pips", "trail_structure_bars", "min_stop_cost_multiple",
    "max_margin_utilisation_pct", "min_deployable_risk_pct", "min_stop_spread_multiple",
    "confluence_risk_tiers", "reject_below_confluence", "post_split_risk_tolerance_pct",
    "exit_slippage_pips", "open_risk_weight", "be_spread_multiple", "trail_require_be_first",
    "be_trigger_tp_level", "trail_trigger_tp_level", "tp_volume_pcts", "max_cluster_risk_pct",
    "max_net_direction_risk_pct", "symbol_cluster_overrides", "strategy_risk_budget_pct",
    "vol_target_annual_pct", "vol_target_lookback_bars", "vol_target_min_scale", "vol_target_max_scale"]


def ep(x) -> float | None:
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x) / (1000 if x > 1e11 else 1)
    try:
        d = datetime.fromisoformat(str(x).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=UTC)).timestamp()


def day(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%d")


def r_stats(rows: list[dict]) -> dict:
    """rows: {t_in, t_out, r} in entry order."""
    rows = sorted(rows, key=lambda x: x["t_in"])
    rs = [x["r"] for x in rows]
    if not rs:
        return {"trades": 0}
    eq = peak = dd = 0.0
    ws = ls = bw = bl = 0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
        if r > 0.02:
            ws, ls = ws + 1, 0
        elif r < -0.02:
            ls, ws = ls + 1, 0
        else:
            ws = ls = 0
        bw, bl = max(bw, ws), max(bl, ls)
    w = [r for r in rs if r > 0.02]
    lo = [r for r in rs if r < -0.02]
    months = defaultdict(float)
    for x in rows:
        months[day(x["t_out"])[:7]] += x["r"]
    mid = rows[0]["t_in"] + (rows[-1]["t_in"] - rows[0]["t_in"]) / 2
    hold = [(x["t_out"] - x["t_in"]) / 3600 for x in rows if x["t_out"] >= x["t_in"]]
    span_w = max(1.0, (rows[-1]["t_in"] - rows[0]["t_in"]) / 604800)
    return {"trades": len(rs), "wins": len(w), "losses": len(lo), "breakeven": len(rs) - len(w) - len(lo),
            "win_rate": round(100 * len(w) / len(rs), 1), "net_r": round(sum(rs), 2), "avg_r": round(sum(rs) / len(rs), 3),
            "pf": round(sum(w) / -sum(lo), 2) if lo else None, "max_dd_r": round(dd, 2),
            "max_win_streak": bw, "max_loss_streak": bl, "best_r": round(max(rs), 2), "worst_r": round(min(rs), 2),
            "avg_win_r": round(sum(w) / len(w), 2) if w else 0, "avg_loss_r": round(sum(lo) / len(lo), 2) if lo else 0,
            "first_half_r": round(sum(x["r"] for x in rows if x["t_in"] < mid), 2),
            "second_half_r": round(sum(x["r"] for x in rows if x["t_in"] >= mid), 2),
            "months": {k: round(v, 2) for k, v in sorted(months.items())},
            "months_up": sum(1 for v in months.values() if v > 0), "months_n": len(months),
            "avg_hold_h": round(statistics.median(hold), 1) if hold else None,
            "trades_per_week": round(len(rs) / span_w, 1)}


def simulate(trades: list[dict], risk_of: dict[str, float], balance: float) -> dict:
    """trades: {src, t_in, t_out, r}. Compounding on one balance."""
    ev = []
    for k, t in enumerate(trades):
        if risk_of.get(t["src"], 0) <= 0:
            continue
        ev.append((t["t_in"], 1, k))
        ev.append((max(t["t_out"], t["t_in"] + 1e-3), 0, k))     # a trade opens before it closes
    ev.sort()
    eq = peak = float(balance)
    dd_pct = dd_usd = 0.0
    dd_start = 0.0
    longest_dd_d = 0.0
    open_risk: dict[int, float] = {}
    by_src = defaultdict(lambda: {"trades": 0, "pnl": 0.0})
    daily = defaultdict(float)
    day_open = {}
    curve = []
    max_conc = max_conc_risk = 0.0
    for t, is_open, k in ev:
        tr = trades[k]
        if is_open:
            open_risk[k] = eq * risk_of[tr["src"]] / 100.0
            max_conc = max(max_conc, len(open_risk))
            max_conc_risk = max(max_conc_risk, sum(open_risk.values()) / eq * 100)
            continue
        d = day(t)
        day_open.setdefault(d, eq)
        risk = open_risk.pop(k)
        pnl = tr["r"] * risk
        eq += pnl
        daily[d] += pnl
        by_src[tr["src"]]["trades"] += 1
        by_src[tr["src"]]["pnl"] += pnl
        if eq >= peak:
            if dd_start:
                longest_dd_d = max(longest_dd_d, (t - dd_start) / 86400)
            peak, dd_start = eq, 0.0
        else:
            dd_start = dd_start or t
            dd_usd = max(dd_usd, peak - eq)
            dd_pct = max(dd_pct, (peak - eq) / peak * 100)
        curve.append((t, eq))
    if dd_start and ev:
        longest_dd_d = max(longest_dd_d, (ev[-1][0] - dd_start) / 86400)
    rets = [daily[d] / day_open[d] * 100 for d in sorted(daily)]
    months = defaultdict(lambda: [None, None])
    for t, e in curve:
        m = day(t)[:7]
        months[m][1] = e
    prev = balance
    mret = {}
    for m in sorted(months):
        end = months[m][1]
        mret[m] = round((end - prev) / prev * 100, 1)
        prev = end
    sd = statistics.pstdev(rets) if len(rets) > 1 else 0
    down = [x for x in rets if x < 0]
    sdd = math.sqrt(sum(x * x for x in down) / len(rets)) if rets else 0
    ret = (eq - balance) / balance * 100
    # one point per day for the chart
    dcurve, last = [], {}
    for t, e in curve:
        last[day(t)] = e
    for d in sorted(last):
        dcurve.append([d, round(last[d], 2)])
    return {"start": balance, "end": round(eq, 2), "return_pct": round(ret, 1), "max_dd_pct": round(dd_pct, 1),
            "max_dd_usd": round(dd_usd, 2), "longest_dd_days": round(longest_dd_d, 1),
            "calmar": round(ret / dd_pct, 2) if dd_pct else None,
            "sharpe_daily_ann": round(statistics.mean(rets) / sd * math.sqrt(252), 2) if sd else None,
            "sortino_daily_ann": round(statistics.mean(rets) / sdd * math.sqrt(252), 2) if sdd else None,
            "best_day_pct": round(max(rets), 1) if rets else None, "worst_day_pct": round(min(rets), 1) if rets else None,
            "trading_days": len(rets), "losing_days": sum(1 for x in rets if x < 0),
            "max_concurrent": int(max_conc), "max_concurrent_risk_pct": round(max_conc_risk, 1),
            "months_pct": mret, "trades": sum(v["trades"] for v in by_src.values()),
            "by_source": {s: {"trades": v["trades"], "pnl": round(v["pnl"], 2),
                              "share_pct": round(v["pnl"] / (eq - balance) * 100, 1) if abs(eq - balance) > 1 else None}
                          for s, v in sorted(by_src.items(), key=lambda kv: -kv[1]["pnl"])},
            "curve": dcurve}


def series(trades, risk_of, balance, start, end):
    """Day by day: closing balance, drawdown from the running high (trade by trade), P&L; plus weeks and months."""
    ev = []
    for k, t in enumerate(trades):
        if risk_of.get(t["src"], 0) > 0:
            ev.append((t["t_in"], 1, k))
            ev.append((max(t["t_out"], t["t_in"] + 1e-3), 0, k))
    ev.sort()
    eq = peak = float(balance)
    open_risk, close_by_day, dd_by_day = {}, {}, {}
    for t, is_open, k in ev:
        if is_open:
            open_risk[k] = eq * risk_of[trades[k]["src"]] / 100.0
            continue
        eq += trades[k]["r"] * open_risk.pop(k)
        peak = max(peak, eq)
        d = day(t)
        close_by_day[d] = eq
        dd_by_day[d] = max(dd_by_day.get(d, 0.0), (peak - eq) / peak * 100)
    days, cur, last = [], start, float(balance)
    hi = float(balance)
    while cur.date() <= end.date():
        d = cur.strftime("%Y-%m-%d")
        if d in close_by_day:
            last = close_by_day[d]
        hi = max(hi, last)
        days.append([d, round(last, 2), round(max(dd_by_day.get(d, 0.0), (hi - last) / hi * 100), 2)])
        cur += timedelta(days=1)
    def bucket(keyf):
        out, prev_end = {}, float(balance)
        for d, e, _ in days:
            out.setdefault(keyf(d), [prev_end, e])
            out[keyf(d)][1] = e
        res, prev = {}, float(balance)
        for k in sorted(out):
            res[k] = round((out[k][1] - prev) / prev * 100, 2) if prev else 0.0
            prev = out[k][1]
        return res
    wk = bucket(lambda d: "%d-W%02d" % datetime.fromisoformat(d).isocalendar()[:2])
    mo = bucket(lambda d: d[:7])
    daily = []
    prev = float(balance)
    for d, e, dd in days:
        daily.append(round((e - prev) / prev * 100, 3) if prev else 0.0)
        prev = e
    return {"days": days, "daily_pct": daily, "weeks_pct": wk, "months_pct": mo}


def walk_forward(trades, sources, balance, target_dd, start, end, split):
    """Weights and scale chosen on trades BEFORE split only, then traded unchanged on the whole period."""
    first = [t for t in trades if t["t_in"] < split.timestamp()]
    act = [s for s in sources if any(t["src"] == s for t in first)]
    _, risk = balanced(first, act, balance, target_dd, start, split)
    if not risk:
        return None, {}, None
    full = simulate(trades, risk, balance)
    oos = simulate([t for t in trades if t["t_in"] >= split.timestamp()], risk, balance)
    return full, risk, oos


def balanced(trades, sources, balance, target_dd, start, end):
    """Inverse daily-R volatility weights, scaled so the worst drawdown is target_dd %."""
    days = []
    d = start
    while d <= end:
        days.append(d.strftime("%Y-%m-%d"))
        d += timedelta(days=1)
    w = {}
    for s in sources:
        per = defaultdict(float)
        for t in trades:
            if t["src"] == s:
                per[day(t["t_out"])] += t["r"]
        xs = [per.get(x, 0.0) for x in days]
        sd = statistics.pstdev(xs) if len(xs) > 1 else 0
        w[s] = 1 / sd if sd > 0 else 0
    tot = sum(w.values())
    if not tot:
        return None, {}
    w = {s: v / tot * len([x for x in w.values() if x]) for s, v in w.items()}      # mean weight 1
    lo, hi = 0.01, 20.0
    for _ in range(40):
        k = (lo + hi) / 2
        res = simulate(trades, {s: k * w[s] for s in w}, balance)
        if res["max_dd_pct"] > target_dd:
            hi = k
        else:
            lo = k
    risk = {s: round(lo * w[s], 3) for s in w}
    return simulate(trades, risk, balance), risk


async def strategies(inp: dict, start: str, end: str, balance: float, save: str | None) -> tuple[list[dict], dict]:
    import backend.api.routes.backtest as bt
    from sqlalchemy import select

    from backend.core.config_schema import UserConfigV2
    from backend.data.database import async_session
    from backend.data.models import User

    risk = dataclasses.asdict(UserConfigV2.from_dict({"risk": dict(inp["risk"])}).risk)
    fields = bt.PortfolioBacktestRequest.model_fields
    kw = {k: v for k, v in risk.items() if k in fields and v is not None}
    if isinstance(kw.get("tp_splits"), (list, tuple)):
        kw["tp_splits"] = ",".join(str(x) for x in kw["tp_splits"])
    for k in list(kw):
        try:
            bt.PortfolioBacktestRequest.model_validate({"symbols": [], k: kw[k]})
        except Exception:  # noqa: BLE001 - a saved value the request types differently: leave the request's own
            print(f"  (request does not take saved {k}={kw[k]!r}; left at the request default)")
            kw.pop(k)
    rows = [{"symbol": s["symbol"], "strategy_id": s["strategy_id"], "slot_id": s["slot_id"],
             "strategy_params": s["strategy_params"], "use_measured_params": s["use_measured_params"],
             "tp1_rr": s["tp1_rr"], "tp_count": s["tp_count"], "risk": s["risk"]} for s in inp["slots"]]
    req = bt.PortfolioBacktestRequest(**{**kw, "symbols": rows, "start_date": start, "end_date": end,
                                         "initial_balance": balance, "replay_enabled": False,
                                         "use_strategy_exit_defaults": bool(risk.get("use_strategy_exit_defaults", True)),
                                         "risk_config": {k: risk[k] for k in PASSTHROUGH if risk.get(k) is not None}})
    snap = {k: getattr(req, k) for k in ("risk_per_trade_pct", "sizing_basis", "max_concurrent_positions",
                                         "max_positions_per_symbol", "max_daily_trades", "max_daily_drawdown_pct",
                                         "max_weekly_drawdown_pct", "max_risk_hard_cap_pct", "tp_count", "tp1_rr",
                                         "be_mode", "trail_mode", "min_rr", "use_strategy_exit_defaults")}
    print("  strategy request: " + ", ".join(f"{k}={v!r}" for k, v in snap.items()), flush=True)
    async with async_session() as db:
        user = (await db.execute(select(User).where(User.email == inp["user_email"]))).scalars().first()
    bt.HAS_REDIS = False

    class _BG:
        def __init__(self):
            self.tasks = []

        def add_task(self, fn, *aa, **k2):
            self.tasks.append((fn, aa, k2))

    bg = _BG()
    bt.USER_BACKTEST_STATE.pop(user.id, None)
    await bt.run_portfolio_backtest_endpoint(req, bg, current_user=user)
    for fn, aa, k2 in bg.tasks:
        await fn(*aa, **k2)
    st = bt.USER_BACKTEST_STATE.get(user.id) or {}
    res = st.get("result") or {}
    if st.get("status") != "complete" or not res:
        raise RuntimeError(f"strategy run failed: {st.get('status')} {str(st.get('error') or st.get('message'))[:400]}")
    trades = res.get("grouped_trades") or res.get("trades") or []
    out = []
    for t in trades:
        r = t.get("pnl_r")
        if r is None:
            r = t.get("realized_rr") or 0.0
        ti = ep(t.get("entry_time_iso") or t.get("entry_time"))
        to = ep(t.get("exit_time_iso") or t.get("exit_time")) or ti
        if ti is None:
            continue
        out.append({"src": f"{t.get('strategy_id')} | {t.get('symbol')}", "kind": "strategy", "t_in": ti, "t_out": to,
                    "r": float(r or 0), "pnl": float(t.get("pnl") or 0), "side": t.get("direction") or t.get("side"),
                    "exit": t.get("exit_reason")})
    rep = res.get("report") or {}
    eng = {"trades": len(trades), "win_rate": rep.get("win_rate"), "profit_factor": rep.get("profit_factor"),
           "max_dd_pct": rep.get("max_drawdown_pct"), "final_balance": res.get("final_balance"),
           "return_pct": round((float(res.get("final_balance") or balance) - balance) / balance * 100, 1),
           "request": {k: (v if isinstance(v, (int, float, str, bool, type(None))) else str(v)) for k, v in snap.items()}}
    print(f"  engine: {eng}", flush=True)
    if save:
        class _Req:
            async def json(self_inner):
                return {"backtest_data": {"title": save}, "save_mode": "SERVER"}
        async with async_session() as db:
            o = await bt.save_backtest_from_client(res.get("backtest_id"), _Req(), current_user=user, db=db)
        eng["saved"] = str(o)[:200]
        print(f"  saved as '{save}'", flush=True)
    return out, eng


async def load_bars(symbol: str, start: datetime) -> dict | None:
    """M1 where this terminal still has it, M5 before that (MT5 keeps ~100,000 bars of each, so M1 reaches back
    ~10 weeks and M5 about a year). The replay walks bars in time order, so the two join without a seam; fills
    and exits in the M5 part are judged on 5-minute bars (coarser: a bar touching stop and target is a loss)."""
    import asyncio as _a

    from backend.copytrade.backtest import _mt5, load_m1
    from backend.mt5.executor import run_mt5

    m1 = await load_m1(symbol, start)
    first_m1 = m1["time"][0] if m1 and m1["time"] else None
    if first_m1 and first_m1 <= start.timestamp() + 86400:
        return m1
    mt5 = await _mt5()
    out = {"time": [], "open": [], "high": [], "low": [], "close": []}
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
        await _a.sleep(0.05)
    if m1 and m1["time"]:
        for k in out:
            out[k] += m1[k]
    out["m5_until"] = first_m1
    return out if out["time"] else None


async def channels(inputs: list[dict], start_dt: datetime) -> tuple[list[dict], list[dict]]:
    from backend.copytrade import mt5ops
    from backend.copytrade.backtest import Result, _exit_kw, messages_to_signals, settings_from_rules, spread_price
    from backend.copytrade.replay import replay
    from backend.copytrade.rules import resolve_symbol

    by_chat: dict[int, dict] = {}
    for k, inp in enumerate(inputs):
        for ch in inp["channels"]:
            c = by_chat.setdefault(int(ch["chat_id"]), {"title": ch["title"], "rules": {}, "msgs": {}})
            c["rules"][inp["instance"]] = ch["rules"]
            for m in ch["messages"]:
                c["msgs"].setdefault(int(m["id"]), m)
    names = await mt5ops.available_symbols()
    bars, spreads = {}, {}
    trades, info = [], []
    first = inputs[0]["instance"]
    for chat, c in by_chat.items():
        msgs = sorted(c["msgs"].values(), key=lambda m: m["id"])
        msgs = [m for m in msgs if datetime.fromisoformat(m["date"]) >= start_dt]
        for inst, rules in c["rules"].items():
            cfg = settings_from_rules(rules)
            sigs = messages_to_signals(msgs, cfg["only_admins"], cfg["follow"])
            rows, status = [], defaultdict(int)
            for x in sigs:
                sym = resolve_symbol(str(x.symbol).upper(), names, rules) or None
                if sym and sym not in bars:
                    bars[sym] = await load_bars(sym, start_dt - timedelta(days=1))
                    spreads[sym] = await spread_price(sym) if bars[sym] else 0.0
                    b = bars[sym]
                    print(f"  bars {sym}: {len(b['time']) if b else 0}"
                          + (f" from {day(b['time'][0])}" if b and b["time"] else "")
                          + (f", M5 until {day(b['m5_until'])}" if b and b.get('m5_until') else ", all M1"), flush=True)
                b = bars.get(sym) if sym else None
                r = replay(x, b, cfg["sl_fraction"], cfg["scheme"], cfg["be_after_tp1"], spreads.get(sym, 0.0),
                           cfg["chase_rule"], cfg["tol_pct"], cfg["skip_if_tp1_passed"], **_exit_kw(cfg)) \
                    if b else Result("NO_DATA")
                status[r.status] += 1
                if r.status == "FILLED" and r.fill_t and r.exit_t:
                    rows.append({"src": f"COPY | {c['title']}", "kind": "copy", "t_in": float(r.fill_t),
                                 "t_out": float(r.exit_t), "r": float(r.r_split), "side": x.side, "exit": r.exit_reason,
                                 "symbol": sym})
            info.append({"title": c["title"], "rules_from": inst, "risk_pct": float(rules.get("risk_pct") or 0),
                         "messages": len(msgs), "signals": len(sigs), "status": dict(status),
                         "first_message": msgs[0]["date"][:10] if msgs else None,
                         "last_message": msgs[-1]["date"][:10] if msgs else None,
                         "rules": {k: rules.get(k) for k in ("risk_pct", "max_legs", "split_weights", "be_after_tp",
                                                            "trail_ladder", "sl_fraction", "zone_entry", "on_first_fill",
                                                            "chase_rule", "follow_breakeven", "follow_close")},
                         "stats": r_stats(rows)})
            if inst == first:
                trades += rows
            print(f"  channel {c['title'][:36]:36s} [{inst} rules] msgs {len(msgs)} signals {len(sigs)} {dict(status)} "
                  f"net {info[-1]['stats'].get('net_r')}R", flush=True)
    return trades, info


async def main_async(a) -> int:
    inputs = [json.loads(Path(p).read_text()) for p in a.inputs]
    start_dt = datetime.fromisoformat(a.start).replace(tzinfo=UTC)
    end = datetime.now(UTC)
    print(f"######## portfolio {a.start} .. {end:%Y-%m-%d %H:%M} UTC, settings from {inputs[0]['instance']}", flush=True)
    # slots: union, first input wins
    seen, slots = set(), []
    for inp in inputs:
        for s in inp["slots"]:
            k = (s["symbol"].upper(), s["strategy_id"])
            if k not in seen:
                seen.add(k)
                slots.append(s)
    inp0 = {**inputs[0], "slots": slots}
    raw = Path(a.out).with_suffix(".raw.json")
    if a.reuse and raw.exists():
        rj = json.loads(raw.read_text())
        strat_trades, eng, copy_trades, ch_info = rj["s"], rj["eng"], rj["c"], rj["ch"]
        end = datetime.fromisoformat(rj["end"])
        print(f"  reused {raw}", flush=True)
    else:
        strat_trades, eng = await strategies(inp0, a.start, end.strftime("%Y-%m-%dT%H:%M:%S"), a.balance, a.save)
        copy_trades, ch_info = await channels(inputs, start_dt)
        raw.write_text(json.dumps({"s": strat_trades, "eng": eng, "c": copy_trades, "ch": ch_info, "end": end.isoformat()},
                                  default=str))
    trades = sorted(strat_trades + copy_trades, key=lambda t: t["t_in"])
    trades = [t for t in trades if t["t_in"] >= start_dt.timestamp()]

    risk0 = dataclasses.asdict(__import__("backend.core.config_schema", fromlist=["UserConfigV2"]).UserConfigV2
                               .from_dict({"risk": dict(inputs[0]["risk"])}).risk)
    slot_risk = {f"{s['strategy_id']} | {s['symbol']}": float((s.get("risk") or {}).get("risk_per_trade_pct")
                                                                  or risk0["risk_per_trade_pct"]) for s in slots}
    ch_risk = {f"COPY | {c['title']}": c["risk_pct"] for c in ch_info if c["rules_from"] == inputs[0]["instance"]}
    sources = sorted({t["src"] for t in trades})
    per = {s: r_stats([t for t in trades if t["src"] == s]) for s in sources}
    for s in list(slot_risk) + list(ch_risk):
        per.setdefault(s, {"trades": 0})
    risk_as_set = {**slot_risk, **ch_risk}
    A = simulate(trades, risk_as_set, a.balance)
    B, riskB = balanced(trades, sources, a.balance, a.target_dd, start_dt, end)
    winners = [s for s in sources if per[s].get("net_r", 0) > 0]
    C, riskC = balanced([t for t in trades if t["src"] in winners], winners, a.balance, a.target_dd, start_dt, end)
    allst = r_stats(trades)
    split = start_dt + (end - start_dt) / 2
    D, riskD, D_oos = walk_forward(trades, sources, a.balance, a.target_dd, start_dt, end, split)
    SER = {k: series(trades, rk, a.balance, start_dt, end) for k, rk in
           (("A", risk_as_set), ("B", riskB), ("C", riskC), ("D", riskD)) if rk}
    # per source: R by month, by ISO week, trades and wins by month
    by_m, by_w = defaultdict(lambda: defaultdict(float)), defaultdict(lambda: defaultdict(float))
    n_m, w_m = defaultdict(lambda: defaultdict(int)), defaultdict(lambda: defaultdict(int))
    for t in trades:
        dd_ = datetime.fromtimestamp(t["t_out"], UTC)
        mk, wk = dd_.strftime("%Y-%m"), "%d-W%02d" % dd_.isocalendar()[:2]
        by_m[t["src"]][mk] += t["r"]
        by_w[t["src"]][wk] += t["r"]
        n_m[t["src"]][mk] += 1
        w_m[t["src"]][mk] += 1 if t["r"] > 0.02 else 0

    print("\n######## per source (R, settings as saved)")
    for s in sorted(per, key=lambda s: -(per[s].get("net_r") or -1e9)):
        p = per[s]
        if not p.get("trades"):
            print(f"  {s[:52]:52s} no trades")
            continue
        print(f"  {s[:52]:52s} n {p['trades']:3d} win {p['win_rate']:5.1f}% net {p['net_r']:+7.2f}R avg {p['avg_r']:+.2f} "
              f"PF {p['pf']} DD {p['max_dd_r']}R W{p['max_win_streak']}/L{p['max_loss_streak']} "
              f"halves {p['first_half_r']:+.1f}/{p['second_half_r']:+.1f} risk {risk_as_set.get(s)}% B {riskB.get(s)}% "
              f"C {riskC.get(s) if riskC else None}%")
    print(f"  ALL {allst['trades']} trades, win {allst['win_rate']}%, net {allst['net_r']}R, PF {allst['pf']}")
    print(f"\n######## D walk-forward: weights and scale from trades before {split:%Y-%m-%d}, then unchanged")
    if D:
        print(f"  whole period: ${D['start']:,.0f} -> ${D['end']:,.0f} ({D['return_pct']:+.1f}%), max DD {D['max_dd_pct']}%")
        print(f"  after the split only: {D_oos['return_pct']:+.1f}%, max DD {D_oos['max_dd_pct']}%, trades {D_oos['trades']}")
    for name, v in (("A as set", A), ("B balanced", B), ("C balanced winners", C)):
        if not v:
            continue
        print(f"\n######## {name}: ${v['start']:,.0f} -> ${v['end']:,.0f} ({v['return_pct']:+.1f}%), max DD {v['max_dd_pct']}% "
              f"(${v['max_dd_usd']:,.0f}, longest {v['longest_dd_days']} d), calmar {v['calmar']}, sharpe {v['sharpe_daily_ann']}, "
              f"sortino {v['sortino_daily_ann']}, best/worst day {v['best_day_pct']}/{v['worst_day_pct']}%, "
              f"losing days {v['losing_days']}/{v['trading_days']}, max open {v['max_concurrent']} "
              f"({v['max_concurrent_risk_pct']}% at risk)")
        print("  months: " + ", ".join(f"{m} {x:+.1f}%" for m, x in v["months_pct"].items()))
    out = {"from": a.start, "to": end.isoformat(), "balance": a.balance, "target_dd": a.target_dd,
           "settings_from": inputs[0]["instance"], "account_risk": {k: risk0.get(k) for k in (
               "risk_per_trade_pct", "sizing_basis", "max_concurrent_positions", "max_positions_per_symbol",
               "max_daily_drawdown_pct", "max_weekly_drawdown_pct", "max_risk_hard_cap_pct", "tp_count", "be_mode",
               "trail_mode", "use_strategy_exit_defaults")},
           "slots": [{k: s[k] for k in ("symbol", "strategy_id", "use_measured_params", "risk")} for s in slots],
           "engine": eng, "channels": ch_info, "per_source": per, "all": allst,
           "risk": {"A": risk_as_set, "B": riskB, "C": riskC, "D": riskD}, "A": A, "B": B, "C": C, "D": D, "D_oos": D_oos,
           "split": split.isoformat(), "series": SER,
           "src_months": {s: dict(v) for s, v in by_m.items()}, "src_weeks": {s: dict(v) for s, v in by_w.items()},
           "src_month_trades": {s: dict(v) for s, v in n_m.items()}, "src_month_wins": {s: dict(v) for s, v in w_m.items()},
           "trades": [{**t, "t_in": datetime.fromtimestamp(t["t_in"], UTC).isoformat()[:16],
                       "t_out": datetime.fromtimestamp(t["t_out"], UTC).isoformat()[:16], "r": round(t["r"], 3)}
                      for t in trades]}
    Path(a.out).write_text(json.dumps(out, default=str))
    print(f"\n-> {a.out}")
    # the same report the app's Portfolio Report page builds, and its PDF
    from backend.backtester import portfolio_report as PR
    kinds = {t["src"]: ("Strategy" if t.get("kind") == "strategy" else "Copy channel") for t in trades}
    notes = [f"Strategies: the portfolio backtester with every enabled slot as saved ({len(slots)} slots) and the account "
             f"risk block from {inputs[0]['instance']}.",
             "Copy channels: the copy-trading replay with each channel's live copy rules; M1 bars where the terminal "
             "still has them, M5 before that. Each channel starts at its first stored message: "
             + ", ".join(f"{c['title']} {c.get('first_message')}" for c in ch_info if c["rules_from"] == inputs[0]["instance"]) + "."]
    rep = PR.build_report(trades, risk_as_set, a.balance, start_dt, end, a.target_dd, kinds, notes)
    stem = Path(a.out).with_suffix("")
    Path(f"{stem}.report.json").write_text(json.dumps(rep, default=str))
    Path(f"{stem}.compact.json").write_text(json.dumps(PR.compact(rep, {"engine": eng, "channels": [
        {k: c.get(k) for k in ("title", "rules_from", "risk_pct", "messages", "signals", "status", "first_message",
                                "last_message", "rules")} | {"stats": {k: c["stats"].get(k) for k in (
                                    "trades", "win_rate", "net_r", "pf", "max_dd_r")}} for c in ch_info]}),
        separators=(",", ":"), ensure_ascii=True).replace("&", "and").replace("=", ":"))
    Path(f"{stem}.pdf").write_bytes(PR.render_pdf(rep))
    print(f"-> {stem}.report.json, {stem}.compact.json, {stem}.pdf")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--inputs", nargs="+", required=True)
    ap.add_argument("--from", dest="start", default="2026-10-01")
    ap.add_argument("--balance", type=float, default=10000.0)
    ap.add_argument("--target-dd", type=float, default=20.0)
    ap.add_argument("--out", default="/tmp/port_full.json")
    ap.add_argument("--save", default=None)
    ap.add_argument("--reuse", action="store_true", help="reuse the trades of the last run (<out>.raw.json)")
    a = ap.parse_args()
    import backend  # noqa: F401
    import MetaTrader5 as mt5
    mt5.initialize()
    return asyncio.run(main_async(a))


if __name__ == "__main__":
    raise SystemExit(main())
