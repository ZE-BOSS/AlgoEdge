"""
scripts/r2026_research.py - the 2026 portfolio study (read-only): every ENABLED strategy slot and copy channel
of one instance's saved settings, from --from to now, on ONE $ balance, with:

  * strategies  the Backtester's portfolio route on the saved account risk block + each slot's own overrides
                (port_full.strategies, kept trade by trade with entry/stop/exit)
  * channels    the copy-trading replay with each channel's live copy rules (fills judged on the bars: a limit
                that price never reaches is NOT filled, a late post is skipped/waits as the live chase rule says)
  * money       broker lots, not R: each trade's lots from the risk budget at that moment, floored to the lot
                step, legs below the minimum lot raised to it when min_lot_floor is on (as live does) - so a
                small account's real risk shows up
  * per source  monthly / weekly results, streaks, best/worst trade, day, week, month
  * Monte Carlo trade-order reshuffles for best / typical / worst case
  * task 1      entry-condition features of winners vs losers (M5 bars before the entry)
  * task 2      Gold Trader Sunny: 10% as set vs 20% split over three legs all closed at TP1 (and the other two
                combinations), money + risk of ruin

    scripts/r.sh demo r2026_research.py --input /tmp/pin_live.json --cache-dirs DIR [DIR..] \
        --from 2026-01-01 --balance 1000 --spreads XAUUSD=0.35 --out /tmp/r2026.json

Writes <out> (everything) and <out>.compact.json (the numbers the PDF needs).
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import math
import random
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
UTC = timezone.utc
# the instance app (cwd, PYTHONPATH=.) provides backend - import it before port_full puts this checkout on the path
import backend  # noqa: E402,F401
sys.path.append(str(HERE))
import port_full as PF  # noqa: E402


def day(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%d")


def wk(t: float) -> str:
    return "%d-W%02d" % datetime.fromtimestamp(t, UTC).isocalendar()[:2]


# ── strategies ───────────────────────────────────────────────────────────────
async def strategies(inp: dict, start: str, end: str, balance: float) -> tuple[list[dict], dict]:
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
        except Exception:  # noqa: BLE001
            print(f"  (request does not take saved {k}={kw[k]!r}; left at the request default)")
            kw.pop(k)
    rows = [{"symbol": s["symbol"], "strategy_id": s["strategy_id"], "slot_id": s["slot_id"],
             "strategy_params": s["strategy_params"], "use_measured_params": s["use_measured_params"],
             "tp1_rr": s["tp1_rr"], "tp_count": s["tp_count"], "risk": s["risk"]} for s in inp["slots"]]
    req = bt.PortfolioBacktestRequest(**{**kw, "symbols": rows, "start_date": start, "end_date": end,
                                         "initial_balance": balance, "replay_enabled": False,
                                         "use_strategy_exit_defaults": bool(risk.get("use_strategy_exit_defaults", True)),
                                         "risk_config": {k: risk[k] for k in PF.PASSTHROUGH if risk.get(k) is not None}})
    snap = {k: getattr(req, k, None) for k in ("risk_per_trade_pct", "sizing_basis", "max_concurrent_positions",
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
    if trades:
        print("  trade keys: " + ", ".join(sorted(trades[0].keys())), flush=True)
    out = []
    for t in trades:
        r = t.get("pnl_r")
        if r is None:
            r = t.get("realized_rr") or 0.0
        ti = PF.ep(t.get("entry_time_iso") or t.get("entry_time"))
        to = PF.ep(t.get("exit_time_iso") or t.get("exit_time")) or ti
        if ti is None:
            continue
        g = lambda *ks: next((t.get(k) for k in ks if t.get(k) is not None), None)  # noqa: E731
        out.append({"src": f"{t.get('strategy_id')} | {t.get('symbol')}", "kind": "strategy", "symbol": t.get("symbol"),
                    "strategy": t.get("strategy_id"), "t_in": ti, "t_out": to, "r": float(r or 0),
                    "pnl_engine": float(t.get("pnl") or 0), "side": str(g("direction", "side") or "").upper(),
                    "exit": t.get("exit_reason"), "entry": g("entry_price", "entry"), "sl": g("initial_stop_loss", "stop_loss", "sl"),
                    "exit_px": g("exit_price"), "lots_engine": g("total_lots", "lot_size", "lots", "volume"),
                    "raw": {k: v for k, v in t.items() if isinstance(v, (int, float, str, bool)) and len(str(v)) < 60}})
    rep = res.get("report") or {}
    eng = {"trades": len(trades), "win_rate": rep.get("win_rate"), "profit_factor": rep.get("profit_factor"),
           "max_dd_pct": rep.get("max_drawdown_pct"), "final_balance": res.get("final_balance"),
           "return_pct": round((float(res.get("final_balance") or balance) - balance) / balance * 100, 1),
           "blocked": {k: v for k, v in (res.get("blocked_signals_summary") or res.get("blocked_summary") or {}).items()}
           if isinstance(res.get("blocked_signals_summary") or res.get("blocked_summary"), dict) else None,
           "request": {k: (v if isinstance(v, (int, float, str, bool, type(None))) else str(v)) for k, v in snap.items()}}
    print(f"  engine: {json.dumps(eng, default=str)[:600]}", flush=True)
    return out, eng


# ── channels ─────────────────────────────────────────────────────────────────
async def channels(inp: dict, cache_dirs: list[str], start_dt: datetime, spreads: dict) -> tuple[list[dict], list[dict], dict]:
    from backend.copytrade import mt5ops
    from backend.copytrade.backtest import _exit_kw, messages_to_signals, settings_from_rules, spread_price
    from backend.copytrade.replay import Result, replay
    from backend.copytrade.rules import resolve_symbol

    names = await mt5ops.available_symbols()
    bars, spr = {}, {}
    rows_all, info, sunny = [], [], {}
    for ch in inp["channels"]:
        msgs = {int(m["id"]): m for m in ch["messages"]}
        n_db = len(msgs)
        for d in cache_dirs:
            p = Path(d) / f"{int(ch['chat_id'])}.json"
            if p.exists():
                for m in json.loads(p.read_text()).get("messages") or []:
                    msgs.setdefault(int(m["id"]), m)
        allm = sorted((m for m in msgs.values() if datetime.fromisoformat(m["date"]) >= start_dt), key=lambda m: m["id"])
        rules = ch["rules"]
        cfg = settings_from_rules(rules)
        sigs = messages_to_signals(allm, cfg["only_admins"], cfg["follow"])
        status = defaultdict(int)
        rows = []
        for x in sigs:
            sym = resolve_symbol(str(x.symbol).upper(), names, rules) or None
            if sym and sym not in bars:
                bars[sym] = await PF.load_bars(sym, start_dt - timedelta(days=1))
                spr[sym] = float(spreads.get(sym) or 0) or (await spread_price(sym) if bars[sym] else 0.0)
                b = bars[sym]
                print(f"  bars {sym}: {len(b['time']) if b else 0}" + (f" from {day(b['time'][0])}" if b and b["time"] else "")
                      + f", spread {spr[sym]}", flush=True)
            b = bars.get(sym) if sym else None
            r = replay(x, b, cfg["sl_fraction"], cfg["scheme"], cfg["be_after_tp1"], spr.get(sym, 0.0),
                       cfg["chase_rule"], cfg["tol_pct"], cfg["skip_if_tp1_passed"], **_exit_kw(cfg)) \
                if b else Result("NO_DATA")
            status[r.status] += 1
            if r.status == "FILLED" and r.fill_t and r.exit_t:
                row = {"src": f"COPY | {ch['title']}", "kind": "copy", "symbol": sym, "t_sig": float(x.t),
                       "t_in": float(r.fill_t), "t_out": float(r.exit_t), "r": float(r.r_split or 0),
                       "r_tp1": float(r.r_tp1 or 0), "tp1_hit": bool(r.tp1_hit), "tps_hit": int(r.tps_hit or 0),
                       "side": x.side, "exit": r.exit_reason, "entry": r.entry, "risk_px": float(r.risk_px or 0),
                       "leg_r": [float(v) for v in (r.leg_r or [])], "weights": [float(v) for v in (r.weights or [])],
                       "leg_filled": list(r.leg_filled or []), "mfe_r": float(r.mfe_r or 0), "mae_r": float(r.mae_r or 0),
                       "n_tps": len(x.tps or [])}
                rows.append(row)
        rows_all += rows
        first = allm[0]["date"][:10] if allm else None
        info.append({"title": ch["title"], "chat_id": ch["chat_id"], "risk_pct": float(rules.get("risk_pct") or 0),
                     "messages": len(allm), "messages_db": n_db, "signals": len(sigs), "status": dict(status),
                     "first_message": first, "last_message": allm[-1]["date"][:10] if allm else None,
                     "rules": {k: rules.get(k) for k in ("risk_pct", "max_legs", "split_weights", "be_after_tp",
                                                        "trail_ladder", "sl_fraction", "zone_entry", "on_first_fill",
                                                        "chase_rule", "follow_breakeven", "follow_close", "min_lot_floor",
                                                        "late_skip_frac", "pending_expiry_hours", "skip_if_tp1_passed")}})
        print(f"  channel {ch['title'][:34]:34s} msgs {len(allm)} (db {n_db}) from {first} signals {len(sigs)} "
              f"{dict(status)}", flush=True)
        if "sunny" in ch["title"].lower():
            sunny = {"title": ch["title"], "rules": rules, "rows": rows, "signals": len(sigs), "status": dict(status)}
    return rows_all, info, {"bars": bars, "spreads": spr, "sunny": sunny}


# ── money (broker lots) ──────────────────────────────────────────────────────
def lpl(spec: dict, dist: float) -> float:
    ts, tv = float(spec.get("trade_tick_size") or 0), float(spec.get("trade_tick_value") or 0)
    return abs(dist) / ts * tv if ts > 0 and tv > 0 else 0.0


def floor_step(v: float, step: float) -> float:
    return math.floor(v / step + 1e-9) * step if step > 0 else v


def trade_money(t: dict, eq: float, risk_pct: float, spec: dict | None, floor_on: bool, notional: bool = False) -> tuple[float, float]:
    """(risk $, pnl $) of one trade at equity eq. Lots from the budget, floored to the step; with floor_on a leg
    below the broker minimum is raised to it (live min_lot_floor); without it such a trade is not taken (0, 0)."""
    budget = eq * risk_pct / 100.0
    if notional and t.get("entry") and t.get("exit_px"):
        ret = (float(t["exit_px"]) - float(t["entry"])) / float(t["entry"]) * (1 if t["side"] in ("BUY", "LONG") else -1)
        notional_ = eq
        if spec and spec.get("volume_max") and spec.get("trade_tick_size") and spec.get("trade_tick_value"):
            per_lot = float(t["entry"]) / float(spec["trade_tick_size"]) * float(spec["trade_tick_value"])
            notional_ = min(eq, float(spec["volume_max"]) * per_lot)
        return notional_ * 0.10, notional_ * ret        # 1x balance (up to the broker's max lot), 10% crash stop
    if not spec:
        return budget, t["r"] * budget
    vmin = float(spec.get("volume_min") or 0.01)
    step = float(spec.get("volume_step") or vmin)
    vmax = float(spec.get("volume_max") or 0) or 1e9
    if t["kind"] == "copy":
        loss1 = lpl(spec, t["risk_px"])
        if loss1 <= 0:
            return budget, t["r"] * budget
        w = t["weights"] or [1.0]
        lr = t["leg_r"] or [t["r"]]
        filled = t["leg_filled"] or [True] * len(w)
        tot = budget / loss1
        s = sum(w) or 1.0
        risk = pnl = 0.0
        for k, (wi, ri) in enumerate(zip(w, lr)):
            if k < len(filled) and not filled[k]:
                continue
            v = min(floor_step(tot * wi / s, step), vmax)
            if v < vmin:
                if not floor_on:
                    continue
                v = vmin
            risk += v * loss1
            pnl += v * loss1 * ri
        return risk, pnl
    dist = abs(float(t["entry"]) - float(t["sl"])) if t.get("entry") and t.get("sl") else 0.0
    loss1 = lpl(spec, dist)
    if loss1 <= 0:
        return budget, t["r"] * budget
    v = min(floor_step(budget / loss1, step), vmax)
    if v < vmin:
        if not floor_on:
            return 0.0, 0.0
        v = vmin
    return v * loss1, v * loss1 * t["r"]


def money(trades: list[dict], risk_of: dict, specs: dict, balance: float, floor_of: dict, notional_src: set,
          ruin_at: float = 0.0, compound: bool = True, scale: float = 1.0) -> dict:
    """compound: size each trade off the balance at that moment; else off the starting balance (fixed $ risk).
    scale: multiply every risk % (0.1 = a tenth of the settings)."""
    ev = []
    for k, t in enumerate(trades):
        if risk_of.get(t["src"], 0) > 0:
            ev.append((t["t_in"], 1, k))
            ev.append((max(t["t_out"], t["t_in"] + 1e-3), 0, k))
    ev.sort()
    eq = peak = float(balance)
    dd_pct = dd_usd = 0.0
    dd_peak_day = dd_trough_day = None
    pk_day = None
    open_: dict[int, tuple[float, float]] = {}
    curve, res = [], {}
    max_open_risk = 0.0
    ruined = None
    for t, is_open, k in ev:
        tr = trades[k]
        if ruined:
            break
        if is_open:
            sym = tr.get("symbol")
            rk, pn = trade_money(tr, eq if compound else float(balance), risk_of[tr["src"]] * scale, specs.get(sym),
                                 floor_of.get(tr["src"], True), tr["src"] in notional_src)
            open_[k] = (rk, pn)
            max_open_risk = max(max_open_risk, sum(v[0] for v in open_.values()) / eq * 100 if eq > 0 else 0)
            continue
        rk, pn = open_.pop(k)
        eq += pn
        res[k] = (rk, pn, eq)
        if eq >= peak:
            peak, pk_day = eq, day(t)
        else:
            if (peak - eq) / peak * 100 > dd_pct:
                dd_pct, dd_usd = (peak - eq) / peak * 100, peak - eq
                dd_peak_day, dd_trough_day = pk_day, day(t)
        curve.append((t, eq))
        if eq <= balance * ruin_at:
            ruined = day(t)
    return {"end": eq, "dd_pct": dd_pct, "dd_usd": dd_usd, "dd_from": dd_peak_day, "dd_to": dd_trough_day,
            "res": res, "curve": curve, "max_open_risk_pct": max_open_risk, "ruined": ruined}


def stats_rows(rows: list[dict]) -> dict:
    """rows with r, pnl, t_in, t_out. Streaks on $ result."""
    rows = sorted(rows, key=lambda x: x["t_out"])
    if not rows:
        return {"n": 0}
    pn = [x["pnl"] for x in rows]
    rs = [x["r"] for x in rows]
    wins = [x for x in rows if x["pnl"] > 0.005]
    loss = [x for x in rows if x["pnl"] < -0.005]
    ws = ls = bw = bl = 0
    for p in pn:
        if p > 0.005:
            ws, ls = ws + 1, 0
        elif p < -0.005:
            ls, ws = ls + 1, 0
        bw, bl = max(bw, ws), max(bl, ls)
    byd, byw, bym = defaultdict(float), defaultdict(float), defaultdict(float)
    nm, wm = defaultdict(int), defaultdict(int)
    for x in rows:
        byd[day(x["t_out"])] += x["pnl"]
        byw[wk(x["t_out"])] += x["pnl"]
        m = day(x["t_out"])[:7]
        bym[m] += x["pnl"]
        nm[m] += 1
        wm[m] += 1 if x["pnl"] > 0.005 else 0
    gw, gl = sum(x["pnl"] for x in wins), -sum(x["pnl"] for x in loss)
    best = max(rows, key=lambda x: x["pnl"])
    worst = min(rows, key=lambda x: x["pnl"])
    dow = defaultdict(lambda: [0, 0, 0.0])
    for x in rows:
        d = datetime.fromtimestamp(x["t_in"], UTC).strftime("%a")
        dow[d][0 if x["pnl"] > 0.005 else 1] += 1
        dow[d][2] += x["pnl"]
    return {"n": len(rows), "w": len(wins), "l": len(loss), "wr": round(100 * len(wins) / len(rows), 1),
            "net": round(sum(pn), 2), "net_r": round(sum(rs), 2), "pf": round(gw / gl, 2) if gl else None,
            "avg_w": round(gw / len(wins), 2) if wins else 0, "avg_l": round(-gl / len(loss), 2) if loss else 0,
            "ws": bw, "ls": bl, "best": [day(best["t_out"]), round(best["pnl"], 2)], "worst": [day(worst["t_out"]), round(worst["pnl"], 2)],
            "best_day": max(byd.items(), key=lambda kv: kv[1]), "worst_day": min(byd.items(), key=lambda kv: kv[1]),
            "best_wk": max(byw.items(), key=lambda kv: kv[1]), "worst_wk": min(byw.items(), key=lambda kv: kv[1]),
            "m": {k: [round(v, 2), nm[k], wm[k]] for k, v in sorted(bym.items())},
            "w_": {k: round(v, 2) for k, v in sorted(byw.items())},
            "dow": {k: [v[0], v[1], round(v[2], 2)] for k, v in dow.items()},
            "first": day(rows[0]["t_in"]), "last": day(rows[-1]["t_out"])}


def monte_carlo(seq: list[tuple[float, float]], balance: float, runs: int = 3000, seed: int = 7) -> dict:
    """seq: (result in R of the $ risked, % of the balance risked) per trade. Bootstrap: the same number of trades
    drawn at random (with replacement) from these, compounding at the same % risk."""
    rnd = random.Random(seed)
    finals, dds, ruin50 = [], [], 0
    n = len(seq)
    for _ in range(runs):
        eq = pk = balance
        dd = 0.0
        for _k in range(n):
            r, rp = seq[rnd.randrange(n)]
            eq += eq * rp / 100.0 * r
            if eq <= 0:
                eq, dd = 0.0, 100.0
                break
            pk = max(pk, eq)
            dd = max(dd, (pk - eq) / pk * 100)
        finals.append(eq)
        dds.append(dd)
        ruin50 += dd >= 50
    finals.sort()
    dds.sort()
    q = lambda xs, p: xs[min(len(xs) - 1, int(p * len(xs)))]  # noqa: E731
    return {"final_p5": round(q(finals, .05), 0), "final_p50": round(q(finals, .5), 0), "final_p95": round(q(finals, .95), 0),
            "dd_p5": round(q(dds, .05), 1), "dd_p50": round(q(dds, .5), 1), "dd_p95": round(q(dds, .95), 1),
            "p_dd50": round(100 * ruin50 / runs, 1), "p_loss": round(100 * sum(1 for f in finals if f < balance) / runs, 1)}


# ── task 1: entry features ───────────────────────────────────────────────────
def m5_from(b: dict) -> dict:
    """bars M1/M5 merged -> M5 (5-minute buckets)."""
    out = {"time": [], "open": [], "high": [], "low": [], "close": []}
    cur = None
    for t, o, h, l, c in zip(b["time"], b["open"], b["high"], b["low"], b["close"]):
        k = int(t) // 300 * 300
        if k != cur:
            out["time"].append(k)
            out["open"].append(o)
            out["high"].append(h)
            out["low"].append(l)
            out["close"].append(c)
            cur = k
        else:
            out["high"][-1] = max(out["high"][-1], h)
            out["low"][-1] = min(out["low"][-1], l)
            out["close"][-1] = c
    return out


def ema(xs, n):
    k = 2 / (n + 1)
    out, e = [], None
    for x in xs:
        e = x if e is None else e + k * (x - e)
        out.append(e)
    return out


def indicators(b: dict) -> dict:
    c, h, l = b["close"], b["high"], b["low"]
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    atr = []
    a = None
    for x in tr:
        a = x if a is None else a + (x - a) / 14
        atr.append(a)
    gains, losses = [0.0], [0.0]
    for i in range(1, len(c)):
        d = c[i] - c[i - 1]
        gains.append(max(d, 0))
        losses.append(max(-d, 0))
    rsi, ag, al = [], None, None
    for g, lo in zip(gains, losses):
        ag = g if ag is None else ag + (g - ag) / 14
        al = lo if al is None else al + (lo - al) / 14
        rsi.append(100 - 100 / (1 + ag / al) if al else 100.0)
    return {"e20": ema(c, 20), "e50": ema(c, 50), "e200": ema(c, 200), "atr": atr, "rsi": rsi}


def features(b: dict, ind: dict, t: float, side: str) -> dict | None:
    from backend.copytrade.replay import _first_index
    i = _first_index(b["time"], int(t)) - 1          # the last bar CLOSED before the entry / message
    if i < 220 or b["time"][i] + 300 > t + 1:
        i -= 1
    if i < 220:
        return None
    d = 1 if side in ("BUY", "LONG") else -1
    o, h, l, c = (b[k][i] for k in ("open", "high", "low", "close"))
    o1, h1, l1, c1 = (b[k][i - 1] for k in ("open", "high", "low", "close"))
    rng = max(h - l, 1e-9)
    body = abs(c - o)
    up, dn = h - max(o, c), min(o, c) - l
    rej = dn if d == 1 else up          # wick against the trade: buyers rejected the lows
    atr = ind["atr"][i] or 1e-9
    med_atr = statistics.median(ind["atr"][i - 100:i]) or atr
    hr = datetime.fromtimestamp(t, UTC).hour
    hi20, lo20 = max(b["high"][i - 20:i]), min(b["low"][i - 20:i])
    f = {
        "candle with the trade": d * (c - o) > 0,
        "strong body (>=60% of range)": body / rng >= 0.6,
        "doji / indecision (<=20% body)": body / rng <= 0.2,
        "rejection wick against the trade (pin)": rej / rng >= 0.5,
        "engulfing in the trade direction": d * (c - o) > 0 and body > abs(c1 - o1) and d * (c1 - o1) < 0,
        "inside bar": h <= h1 and l >= l1,
        "3 closes in a row with the trade": all(d * (b["close"][i - k] - b["close"][i - k - 1]) > 0 for k in range(3)),
        "with the EMA50 trend": d * (c - ind["e50"][i]) > 0,
        "with the EMA200 trend": d * (c - ind["e200"][i]) > 0,
        "EMA50 sloping with the trade": d * (ind["e50"][i] - ind["e50"][i - 10]) > 0,
        "stretched >1.5 ATR from EMA20": abs(c - ind["e20"][i]) / atr > 1.5,
        "chasing: moved >2 ATR in last hour": d * (c - b["close"][i - 12]) > 2 * atr,
        "against last hour's move": d * (c - b["close"][i - 12]) < -1 * atr,
        "high volatility (ATR >1.3x normal)": atr > 1.3 * med_atr,
        "quiet market (ATR <0.8x normal)": atr < 0.8 * med_atr,
        "RSI stretched in trade direction (buy>70 / sell<30)": (ind["rsi"][i] > 70) if d == 1 else (ind["rsi"][i] < 30),
        "RSI stretched against (buy<30 / sell>70)": (ind["rsi"][i] < 30) if d == 1 else (ind["rsi"][i] > 70),
        "entry at the 20-bar extreme (breakout side)": (c >= hi20 - 0.25 * atr) if d == 1 else (c <= lo20 + 0.25 * atr),
        "entry at the opposite 20-bar extreme (fade)": (c <= lo20 + 0.25 * atr) if d == 1 else (c >= hi20 - 0.25 * atr),
        "session: Asia 00-07 UTC": hr < 7,
        "session: London 07-12 UTC": 7 <= hr < 12,
        "session: NY overlap 12-16 UTC": 12 <= hr < 16,
        "session: late US 16-21 UTC": 16 <= hr < 21,
        "BUY trade": d == 1,
    }
    return f


def feature_table(rows: list[dict], key_win) -> list[list]:
    agg = defaultdict(lambda: [0, 0, 0, 0, 0.0, 0.0])     # n_true, w_true, n_false, w_false, r_true, r_false
    base_n = len(rows)
    base_w = sum(1 for x in rows if key_win(x))
    for x in rows:
        win = key_win(x)
        for k, v in x["f"].items():
            a = agg[k]
            if v:
                a[0] += 1
                a[1] += win
                a[4] += x["r"]
            else:
                a[2] += 1
                a[3] += win
                a[5] += x["r"]
    out = []
    for k, (nt, wt, nf, wf, rt, rf) in agg.items():
        if nt < 8 or nf < 8:
            continue
        wr_t, wr_f = 100 * wt / nt, 100 * wf / nf
        out.append([k, nt, round(wr_t, 1), round(rt / nt, 2), nf, round(wr_f, 1), round(rf / nf, 2), round(wr_t - wr_f, 1)])
    out.sort(key=lambda r: -abs(r[7]))
    return [["base", base_n, round(100 * base_w / base_n, 1) if base_n else None]] + out


# ── main ─────────────────────────────────────────────────────────────────────
async def main_async(a) -> int:
    inp = json.loads(Path(a.input).read_text())
    start_dt = datetime.fromisoformat(a.start).replace(tzinfo=UTC)
    end = datetime.now(UTC)
    spreads = dict(kv.split("=", 1) for kv in (a.spreads or []))
    spreads = {k: float(v) for k, v in spreads.items()}
    out_p = Path(a.out)
    raw = out_p.with_suffix(".raw.json")
    print(f"######## {inp['instance']} settings, {a.start} .. {end:%Y-%m-%d %H:%M} UTC, ${a.balance:,.0f}", flush=True)

    # specs
    import MetaTrader5 as mt5
    specs = {}
    for sym in {s["symbol"] for s in inp["slots"]} | {"XAUUSD", "US Tech 100"}:
        info = mt5.symbol_info(sym)
        if info is not None:
            specs[sym] = {k: getattr(info, k, None) for k in ("trade_tick_size", "trade_tick_value", "volume_min",
                                                              "volume_step", "volume_max", "point")}
    print(f"  specs: {specs}", flush=True)

    if a.reuse and raw.exists():
        rj = json.loads(raw.read_text())
        st_tr, eng, cp_tr, ch_info, sunny = rj["s"], rj["eng"], rj["c"], rj["ch"], rj["sunny"]
        bars = None
    else:
        st_tr, eng = await strategies(inp, a.start, end.strftime("%Y-%m-%dT%H:%M:%S"), a.balance)
        cp_tr, ch_info, extra = await channels(inp, a.cache_dirs or [], start_dt, spreads)
        sunny = {k: v for k, v in extra["sunny"].items()}
        bars = extra["bars"]
        raw.write_text(json.dumps({"s": st_tr, "eng": eng, "c": cp_tr, "ch": ch_info, "sunny": sunny}, default=str))
    for sym in {t.get("symbol") for t in st_tr + cp_tr} - set(specs) - {None}:
        info = mt5.symbol_info(sym)
        if info is not None:
            specs[sym] = {k: getattr(info, k, None) for k in ("trade_tick_size", "trade_tick_value", "volume_min",
                                                              "volume_step", "volume_max", "point")}
    trades = sorted([t for t in st_tr + cp_tr if t["t_in"] >= start_dt.timestamp()], key=lambda t: t["t_in"])
    risk0 = dataclasses.asdict(__import__("backend.core.config_schema", fromlist=["UserConfigV2"]).UserConfigV2
                               .from_dict({"risk": dict(inp["risk"])}).risk)
    slot_risk = {f"{s['strategy_id']} | {s['symbol']}": float((s.get("risk") or {}).get("risk_per_trade_pct")
                                                                  or risk0["risk_per_trade_pct"]) for s in inp["slots"]}
    ch_risk = {f"COPY | {c['title']}": c["risk_pct"] for c in ch_info}
    risk_of = {**slot_risk, **ch_risk}
    floor_of = {k: bool(risk0.get("min_lot_floor", False)) for k in slot_risk}
    floor_of.update({f"COPY | {c['title']}": bool((c.get("rules") or {}).get("min_lot_floor", True)) for c in ch_info})
    notional = {k for k in slot_risk if "DipBuy" in k}
    print(f"  risk: {risk_of}\n  floor: {floor_of}\n  notional: {notional}", flush=True)

    M = money(trades, risk_of, specs, a.balance, floor_of, notional, ruin_at=0.0)
    F = money(trades, risk_of, specs, a.balance, floor_of, notional, compound=False)
    L = money(trades, risk_of, specs, a.balance, floor_of, notional, scale=0.1)
    for k, (rk, pn, eq) in M["res"].items():
        trades[k]["pnl_c"] = pn
        trades[k]["risk_c"] = rk
        trades[k]["eq_c"] = eq
    for k, (rk, pn, eq) in F["res"].items():
        trades[k]["pnl"] = pn
        trades[k]["risk_usd"] = rk
        trades[k]["eq_after"] = eq
    done = [t for t in trades if "pnl" in t]

    def daily(m):
        cd_, out_, dd_, last_, hi_, cur_ = {}, [], [], a.balance, a.balance, start_dt
        for t_, e_ in m["curve"]:
            cd_[day(t_)] = e_
        while cur_.date() <= end.date():
            d_ = cur_.strftime("%Y-%m-%d")
            last_ = cd_.get(d_, last_)
            hi_ = max(hi_, last_)
            out_.append([d_, round(last_, 2)])
            dd_.append(round((hi_ - last_) / hi_ * 100, 2) if hi_ > 0 else 0)
            cur_ += timedelta(days=1)
        return out_, dd_

    def summ(m):
        return {"end": round(m["end"], 2), "ret": round((m["end"] - a.balance) / a.balance * 100, 1),
                "dd": round(m["dd_pct"], 1), "dd_usd": round(m["dd_usd"], 2), "dd_from": m["dd_from"], "dd_to": m["dd_to"],
                "mor": round(m["max_open_risk_pct"], 1)}
    views = {}
    for nm, m in (("compound", M), ("fixed", F), ("tenth", L)):
        cv, dv = daily(m)
        views[nm] = {**summ(m), "curve": cv, "dd_curve": dv}
    # daily curve + drawdown series (fixed risk = the per-source $ view)
    curve = F["curve"]
    days_eq, cur, last, hi = [], start_dt, a.balance, a.balance
    cd = {}
    for t, e in curve:
        cd[day(t)] = e
    dd_curve = []
    while cur.date() <= end.date():
        d = cur.strftime("%Y-%m-%d")
        last = cd.get(d, last)
        hi = max(hi, last)
        days_eq.append([d, round(last, 2)])
        dd_curve.append(round((hi - last) / hi * 100, 2))
        cur += timedelta(days=1)

    def bucket(keyf):
        o, prev = {}, a.balance
        for d, e in days_eq:
            o.setdefault(keyf(d), [prev, e])
            o[keyf(d)][1] = e
            prev = e
        return {k: [round(v[1] - v[0], 2), round((v[1] - v[0]) / v[0] * 100, 2) if v[0] else 0, round(v[1], 2)]
                for k, v in sorted(o.items())}
    months = bucket(lambda d: d[:7])
    weeks = bucket(lambda d: "%d-W%02d" % datetime.fromisoformat(d).isocalendar()[:2])
    per = {s: stats_rows([t for t in done if t["src"] == s]) for s in sorted({t["src"] for t in done})}
    for s in risk_of:
        per.setdefault(s, {"n": 0})
    allst = stats_rows(done)
    # sub-portfolios: strategies only / copy only
    sub = {}
    for name, keep in (("strategies", lambda t: t["kind"] == "strategy"), ("copy", lambda t: t["kind"] == "copy")):
        tt = sorted([dict(t) for t in trades if keep(t)], key=lambda t: t["t_in"])
        m2 = money(tt, risk_of, specs, a.balance, floor_of, notional)
        m3 = money(tt, risk_of, specs, a.balance, floor_of, notional, compound=False)
        m4 = money(tt, risk_of, specs, a.balance, floor_of, notional, scale=0.1)
        sub[name] = {"n": len(m2["res"]), "compound": summ(m2), "fixed": summ(m3), "tenth": summ(m4)}
    # Monte Carlo on the effective % risk each trade carried
    seq = []
    for t in done:
        if t.get("risk_usd", 0) > 0:
            seq.append((t["pnl"] / t["risk_usd"], t["risk_usd"] / a.balance * 100))
    mc = monte_carlo(seq, a.balance)
    mc_tenth = monte_carlo([(r_, p_ / 10) for r_, p_ in seq], a.balance)
    eff_risk = defaultdict(list)
    for t in done:
        if t.get("risk_usd"):
            eff_risk[t["src"]].append(t["risk_usd"] / a.balance * 100)
    eff = {s: [round(statistics.median(v), 1), round(max(v), 1)] for s, v in eff_risk.items()}

    # ── task 2: Sunny ──
    t2 = None
    if sunny and sunny.get("rows"):
        rows = sorted(sunny["rows"], key=lambda t: t["t_in"])
        sym = rows[0]["symbol"]
        variants = {}
        for name, rp, tp1_all in (("A: 10% as set (3 legs, own targets)", 10.0, False),
                                  ("B: 20%, 3 legs all at TP1", 20.0, True),
                                  ("C: 10%, 3 legs all at TP1", 10.0, True),
                                  ("D: 20% as set (3 legs, own targets)", 20.0, False)):
            tt = []
            for t in rows:
                x = dict(t)
                x["src"] = "S"
                if tp1_all:
                    n = max(1, len(x["weights"]) or 1)
                    x["leg_r"] = [x["r_tp1"]] * n
                    x["weights"] = [1.0] * n
                    x["leg_filled"] = []
                    x["r"] = x["r_tp1"]
                tt.append(x)
            m = money(tt, {"S": rp}, specs, a.balance, {"S": True}, set(), ruin_at=0.0)
            mf = money(tt, {"S": rp}, specs, a.balance, {"S": True}, set(), compound=False)
            rr = [(v[1] / v[0] if v[0] else 0.0, v[0] / (v[2] - v[1]) * 100 if v[2] - v[1] > 0 else rp)
                  for k, v in m["res"].items()]
            pn = [v[1] for v in m["res"].values()]
            gw, gl = sum(p for p in pn if p > 0), -sum(p for p in pn if p < 0)
            wins = sum(1 for p in pn if p > 0.005)
            st = stats_rows([{**tt[k], "pnl": v[1]} for k, v in m["res"].items()])
            variants[name] = {"n": len(pn), "wr": round(100 * wins / len(pn), 1) if pn else None,
                              "pf": round(gw / gl, 2) if gl else None, "net": round(sum(pn), 2),
                              "end": round(m["end"], 2), "ret": round((m["end"] - a.balance) / a.balance * 100, 1),
                              "dd": round(m["dd_pct"], 1), "avg": round(sum(pn) / len(pn), 2) if pn else None,
                              "avg_r": round(sum(x[0] for x in rr) / len(rr), 3) if rr else None,
                              "avg_loss": st.get("avg_l"), "avg_win": st.get("avg_w"), "ws": st.get("ws"), "ls": st.get("ls"),
                              "worst": st.get("worst"), "months": {k: v[0] for k, v in (st.get("m") or {}).items()},
                              "mc": monte_carlo(rr, a.balance),
                              "eff_risk_median": round(statistics.median([x[1] for x in rr]), 1) if rr else None,
                              "fixed_net": round(mf["end"] - a.balance, 2), "fixed_dd": round(mf["dd_pct"], 1),
                              "fixed_dd_usd": round(mf["dd_usd"], 2)}
        tp1 = sum(1 for t in rows if t["tp1_hit"])
        t2 = {"title": sunny["title"], "rules": {k: sunny["rules"].get(k) for k in ("risk_pct", "max_legs", "split_weights",
                                                                               "be_after_tp", "sl_fraction")},
              "signals": sunny["signals"], "status": sunny["status"], "filled": len(rows),
              "tp1_rate": round(100 * tp1 / len(rows), 1) if rows else None,
              "tp2_rate": round(100 * sum(1 for t in rows if t["tps_hit"] >= 2) / len(rows), 1) if rows else None,
              "tp3_rate": round(100 * sum(1 for t in rows if t["tps_hit"] >= 3) / len(rows), 1) if rows else None,
              "first": day(rows[0]["t_in"]) if rows else None, "variants": variants}
        # breakeven win rate needed for all-at-TP1: avg TP1 R vs loss R
        wr_ = [t["r_tp1"] for t in rows if t["r_tp1"] > 0]
        lr_ = [t["r_tp1"] for t in rows if t["r_tp1"] < 0]
        if wr_ and lr_:
            aw, al = statistics.mean(wr_), -statistics.mean(lr_)
            t2["tp1_avg_win_r"], t2["tp1_avg_loss_r"] = round(aw, 2), round(al, 2)
            t2["breakeven_wr_tp1"] = round(100 * al / (aw + al), 1)
            # risk of losing streaks at the observed TP1 win rate
            p = t2["tp1_rate"] / 100
            t2["p_5_losses_in_row_within_100"] = round(100 * (1 - (1 - (1 - p) ** 5) ** (100 / 5)), 1)

    # ── task 1: entry features ──
    t1 = None
    if True:
        bars = bars or {}
        m5 = {}
        for sym in {t["symbol"] for t in done}:
            b = bars.get(sym)
            if b is None:
                b = await PF.load_bars(sym, start_dt - timedelta(days=3))
            if b:
                m5[sym] = m5_from(b)
        ind = {s: indicators(b) for s, b in m5.items()}
        groups = defaultdict(list)
        mfe_l, mae_w = [], []
        for t in done:
            b = m5.get(t["symbol"])
            if not b:
                continue
            f = features(b, ind[t["symbol"]], t.get("t_sig") or t["t_in"], t["side"])
            if f is None:
                continue
            x = {"f": f, "r": t["r"], "win": t["r"] > 0.02}
            groups["All strategies" if t["kind"] == "strategy" else "All copy channels"].append(x)
            groups[t["src"]].append(x)
            if t["kind"] == "copy":
                if t["r"] < -0.02:
                    mfe_l.append(t["mfe_r"])
                elif t["r"] > 0.02:
                    mae_w.append(t["mae_r"])
        t1 = {g: feature_table(v, lambda x: x["win"])[:13] for g, v in groups.items() if len(v) >= 30}
        if mfe_l:
            t1["_losers_mfe"] = {"n": len(mfe_l), "reached_0.5R": round(100 * sum(1 for v in mfe_l if v >= .5) / len(mfe_l), 1),
                                 "reached_1R": round(100 * sum(1 for v in mfe_l if v >= 1) / len(mfe_l), 1),
                                 "median": round(statistics.median(mfe_l), 2)}
        if mae_w:
            t1["_winners_mae"] = {"n": len(mae_w), "dipped_0.5R": round(100 * sum(1 for v in mae_w if v >= .5) / len(mae_w), 1),
                                  "median": round(statistics.median(mae_w), 2)}

    full = {"from": a.start, "to": end.isoformat(), "balance": a.balance, "instance": inp["instance"],
            "account_risk": {k: risk0.get(k) for k in ("risk_per_trade_pct", "sizing_basis", "max_positions_per_symbol",
                                                       "max_daily_drawdown_pct", "max_weekly_drawdown_pct",
                                                       "max_risk_hard_cap_pct", "tp_count", "tp1_rr", "trail_mode",
                                                       "min_lot_floor", "min_rr")},
            "slots": [{k: s[k] for k in ("symbol", "strategy_id", "risk", "strategy_params")} for s in inp["slots"]],
            "engine": eng, "channels": ch_info, "risk_of": risk_of, "eff_risk": eff,
            "end": round(M["end"], 2), "ret": round((M["end"] - a.balance) / a.balance * 100, 1),
            "dd": round(M["dd_pct"], 1), "dd_usd": round(M["dd_usd"], 2), "dd_from": M["dd_from"], "dd_to": M["dd_to"],
            "max_open_risk": round(M["max_open_risk_pct"], 1), "all": allst, "per": per, "sub": sub, "mc": mc,
            "mc_tenth": mc_tenth, "views": views,
            "months": months, "weeks": weeks, "curve": days_eq, "dd_curve": dd_curve, "t1": t1, "t2": t2}
    out_p.write_text(json.dumps(full, default=str))
    # compact: drop per-source weekly maps and thin the curve to one point every 2 days
    comp = json.loads(json.dumps(full, default=str))
    comp["curve"] = [x for k, x in enumerate(days_eq) if k % 2 == 0 or k == len(days_eq) - 1]
    comp["dd_curve"] = [x for k, x in enumerate(dd_curve) if k % 2 == 0 or k == len(dd_curve) - 1]
    for s in comp["per"].values():
        s.pop("w_", None)
    Path(str(out_p) + ".compact.json").write_text(json.dumps(comp, separators=(",", ":"), ensure_ascii=True, default=str))
    print(f"\n######## ${a.balance:,.0f} -> ${M['end']:,.2f} ({full['ret']:+.1f}%), max DD {full['dd']}% "
          f"(${full['dd_usd']:,.0f}, {M['dd_from']} -> {M['dd_to']}), max open risk {full['max_open_risk']}%", flush=True)
    for s, p in sorted(per.items(), key=lambda kv: -(kv[1].get("net") or -1e9)):
        if p.get("n"):
            print(f"  {s[:46]:46s} n {p['n']:4d} wr {p['wr']:5.1f} net ${p['net']:>10,.2f} PF {p['pf']} W{p['ws']}/L{p['ls']}")
    print(f"  MC: {mc}\n  sub: {sub}\n  -> {out_p} ({out_p.stat().st_size//1024} KB), compact "
          f"{Path(str(out_p) + '.compact.json').stat().st_size//1024} KB", flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--cache-dirs", nargs="*", default=[])
    ap.add_argument("--from", dest="start", default="2026-01-01")
    ap.add_argument("--balance", type=float, default=1000.0)
    ap.add_argument("--spreads", nargs="*", default=[])
    ap.add_argument("--out", default="/tmp/r2026.json")
    ap.add_argument("--reuse", action="store_true")
    a = ap.parse_args()
    import backend  # noqa: F401
    import MetaTrader5 as mt5
    mt5.initialize()
    return asyncio.run(main_async(a))


if __name__ == "__main__":
    raise SystemExit(main())
