"""
scripts/ct_exit_grid.py - the selected signal groups on the CURRENT copy rules, then exit variations.

    cd /opt/algoedge/<inst>/app && PYTHONPATH=. ../venv/bin/python scripts/ct_exit_grid.py [--days 90] [--balance N]

1. Prints the copy rules each enabled channel trades with now (risk, split, breakeven after TPn, ladder,
   stop fraction, offset) and how far TP1 is from the entry compared with the stop.
2. Replays every enabled channel on its CURRENT rules - the same replay the copy-trading backtester uses,
   which now follows be_after_tp / trail_ladder / be_offset_pct - and runs them as one account at the
   current risk % (compounding, each channel's max open signals).
3. Replays exit variations (breakeven after TP1 / TP2 / TP3 / never, the ladder, stop fraction, split,
   breakeven offset) and ranks them by return / max drawdown, with win rate, winning and losing streaks,
   how many trades reached TP1 and then closed at breakeven, and the result on the last 30% of the
   period (chosen on nothing - every row is shown on both halves) so a lucky setting stands out.
4. Live: per closed copied signal, did leg 1 win and the rest close at ~0 (TP1 then breakeven)?
"""
from __future__ import annotations

import argparse
import asyncio
import statistics as st
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
UTC = timezone.utc


def streaks(rs):
    bw = bl = cw = cl = 0
    for r in rs:
        if r > 0.05:
            cw, cl = cw + 1, 0
        elif r < -0.05:
            cl, cw = cl + 1, 0
        else:
            cw = cl = 0
        bw, bl = max(bw, cw), max(bl, cl)
    return bw, bl


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=90)
    ap.add_argument("--balance", type=float, default=0.0, help="0 = the MT5 account balance")
    ap.add_argument("--source", choices=("db", "telegram"), default="db",
                    help="db = the messages the live copier received and stored (no Telegram login from this "
                         "script, which could clash with the running copier's session); telegram = the "
                         "backtester's 1-hour cache only (filled by a backtest run in the app)")
    a = ap.parse_args()

    import backend  # noqa: F401  (installs the MT5 bridge on Linux)
    import MetaTrader5 as _mt5
    from sqlalchemy import select

    from backend.mt5.executor import run_mt5
    await run_mt5(_mt5.initialize)
    from backend.copytrade import backtest as bt
    from backend.copytrade import mt5ops
    from backend.copytrade.models import CopyTradeChannel, CopyTradeOrder, CopyTradeSettings, CopyTradeSignal
    from backend.copytrade.replay import replay, summarise
    from backend.copytrade.rules import merge_rules, resolve_symbol
    from backend.data.database import async_session

    async with async_session() as s:
        users = (await s.execute(select(CopyTradeSettings))).scalars().all()
        chans = (await s.execute(select(CopyTradeChannel).where(CopyTradeChannel.enabled.is_(True)))).scalars().all()
    if not chans:
        print("no enabled channels")
        return 0
    names = await mt5ops.available_symbols()
    bal = a.balance
    if not bal:
        acct = await mt5ops.account_summary() or {}
        bal = float(acct.get("balance") or 10000.0)
    start = datetime.now(UTC) - timedelta(days=a.days + 1)
    bars, spreads, specs = {}, {}, {}

    data = []   # (title, rules, cfg, [(sig, bars, spread)])
    for ch in chans:
        st_ = next((u for u in users if u.user_id == ch.user_id), None)
        rules = merge_rules(st_.rules if st_ else None, ch.rules)
        cfg = bt.settings_from_rules(rules)
        if a.source == "db":
            since = datetime.now(UTC) - timedelta(days=a.days)
            async with async_session() as s2:
                ms = (await s2.execute(select(CopyTradeSignal).where(
                    CopyTradeSignal.channel_id == ch.id, CopyTradeSignal.created_at >= since.replace(tzinfo=None))
                    .order_by(CopyTradeSignal.msg_id))).scalars().all()
            seen = {}
            for m in ms:                               # an edited message is stored again: keep the last text
                seen[m.msg_id] = {"id": int(m.msg_id), "date": m.created_at.replace(tzinfo=UTC).isoformat(),
                                  "text": m.text or "", "reply_to": int(m.reply_to) if m.reply_to else None,
                                  "from_admin": True}
            msgs = sorted(seen.values(), key=lambda m: m["id"])
        else:
            if not bt._cache_path(ch.chat_id).exists():
                print(f"  {ch.title}: no cached Telegram history - run a backtest in the app first")
                continue
            msgs = (await bt.channel_history(ch.user_id, ch.chat_id, a.days))["messages"]
        sigs = bt.messages_to_signals(msgs, cfg["only_admins"], cfg["follow"])
        items = []
        for x in sigs:
            sym = resolve_symbol(str(x.symbol).upper(), names, rules) or None
            if sym and sym not in bars:
                bars[sym] = await bt.load_m1(sym, start)
                spreads[sym] = await bt.spread_price(sym) if bars[sym] else 0.0
            if sym and bars.get(sym):
                if sym not in specs:
                    specs[sym] = await mt5ops.symbol_spec(sym)
                items.append((x, bars[sym], spreads[sym], sym))
        data.append((ch.title or str(ch.chat_id), rules, cfg, items, ch))

    print(f"== CURRENT COPY RULES (account balance {bal:,.2f}, last {a.days} days)")
    for title, rules, cfg, items, _ in data:
        print(f"  {title[:34]:34s} risk {rules.get('risk_mode')} {rules.get('risk_pct')}% | split {rules.get('split_weights') or 'equal'}"
              f" | BE after TP{cfg['be_after_tp'] or '-'} | ladder {cfg['trail_ladder']} | stop x{cfg['sl_fraction']}"
              f" | BE offset {cfg['be_offset_pct']}% / min ${rules.get('be_min_profit_usd')} | stack@TP1 {rules.get('stack_at_tp1')}"
              f" | min-lot floor {rules.get('min_lot_floor')} | signals {len(items)}")
        ratios = []
        for x, b, _, _ in items:
            e = x.entry if x.entry is not None else None
            if e is None or not x.tps or abs(e - x.sl) <= 0:
                continue
            ratios.append(abs(x.tps[0] - e) / abs(e - x.sl))
        if ratios:
            ratios.sort()
            print(f"      TP1 distance / stop distance: median {st.median(ratios):.2f}R, "
                  f"{sum(r < 0.5 for r in ratios) / len(ratios):.0%} under 0.5R, {sum(r < 0.3 for r in ratios) / len(ratios):.0%} under 0.3R")

    # 3b. legs x risk % x capital, with the live lot sizing (min lot, step, min-lot floor)
    from backend.copytrade.rules import floor_split, loss_per_lot, split_volume

    _memo: dict = {}

    def money(over: dict, capital: float, rpct: float | None = None, floor: bool | None = None):
        """One account, trades in time order; each trade's lots sized at its open from the equity then,
        exactly as the copier does (budget / loss per lot, split by weight, floored to the step; legs
        below the min lot dropped - or, with the min-lot floor, raised to the min lot)."""
        key = repr(sorted(over.items()))
        if key not in _memo:
            ev0 = []
            for title, rules, cfg0, items, ch in data:
                cfg = bt.settings_from_rules(rules, over)
                for x, b, sp, sym in items:
                    r = replay(x, b, cfg["sl_fraction"], cfg["scheme"], cfg["be_after_tp1"], sp, cfg["chase_rule"],
                               cfg["tol_pct"], cfg["skip_if_tp1_passed"], **bt._exit_kw(cfg))
                    if r.status != "FILLED" or not r.leg_r or not specs.get(sym):
                        continue
                    fl0 = rules.get("min_lot_floor", True)
                    rp0 = float(rules.get("risk_pct") or 1.0)
                    ev0.append((r.fill_t, 1, id(r), title, r, specs[sym], fl0, sp, cfg["max_open"], rp0))
                    ev0.append((max(r.exit_t or r.fill_t, r.fill_t), 0, id(r), title, r, specs[sym], fl0, sp, cfg["max_open"], rp0))
            ev0.sort(key=lambda e: (e[0], e[1]))
            _memo[key] = ev0
        evs = [e if floor is None else (*e[:6], floor, *e[7:]) for e in _memo[key]]
        eq = peak = capital
        dd = 0.0
        openp, by = {}, defaultdict(int)
        res, skipped, over_risk, rs = [], 0, [], []
        for t, is_open, k, title, r, spec, fl, sp, cap, rp0 in evs:
            if is_open:
                if cap and by[title] >= cap:
                    continue
                lpl = loss_per_lot(r.entry, r.entry - r.risk_px, spec)
                if lpl <= 0:
                    continue
                budget = eq * (rpct if rpct is not None else rp0) / 100.0
                n = len(r.leg_r)
                vols = split_volume(budget / lpl, r.weights, spec)
                if len(vols) < n:
                    vols = floor_split(budget / lpl, r.weights, spec) if fl else []
                if not vols or len(vols) < n:
                    skipped += 1          # the live copier would drop legs; counted as not taken here
                    continue
                risk_usd = sum(vols) * lpl
                over_risk.append(risk_usd / eq * 100)
                pnl = sum(v * lr for v, lr in zip(vols, r.leg_r)) * lpl - sum(vols) * lpl * (sp / r.risk_px if r.risk_px else 0)
                openp[k] = (pnl, sum(v * lr for v, lr in zip(vols, r.leg_r)) / sum(vols) - (sp / r.risk_px if r.risk_px else 0))
                by[title] += 1
                continue
            if k not in openp:
                continue
            pnl, r_eff = openp.pop(k)
            rs.append(r_eff)
            by[title] -= 1
            eq += pnl
            res.append(pnl)
            peak = max(peak, eq)
            dd = max(dd, (peak - eq) / peak * 100 if peak > 0 else 0)
        w, l = sum(p > 0 for p in res), sum(p < 0 for p in res)
        sw, sl_ = streaks([1 if p > 0 else -1 if p < 0 else 0 for p in res])
        cut = int(len(rs) * 0.7)
        gains, losses_ = sum(p for p in res if p > 0), -sum(p for p in res if p < 0)
        return {"ret": (eq / capital - 1) * 100, "dd": dd, "n": len(res), "wr": w / max(1, w + l),
                "pf": gains / losses_ if losses_ else 0.0, "net_r": sum(rs),
                "early70_r": sum(rs[:cut]), "late30_r": sum(rs[cut:]),
                "win_streak": sw, "loss_streak": sl_, "skipped": skipped,
                "risk_med": st.median(over_risk) if over_risk else 0, "risk_max": max(over_risk) if over_risk else 0}

    def run(over: dict):
        per = {}
        for title, rules, cfg0, items, ch in data:
            cfg = bt.settings_from_rules(rules, over)
            pairs = []
            for x, b, sp, _sym in items:
                r = replay(x, b, cfg["sl_fraction"], cfg["scheme"], cfg["be_after_tp1"], sp, cfg["chase_rule"],
                           cfg["tol_pct"], cfg["skip_if_tp1_passed"], **bt._exit_kw(cfg))
                pairs.append((x, r))
            per[title] = summarise(pairs)
        m = money(over, bal)                          # each channel's own risk %, real lot sizing
        return {
            **{k: m[k] for k in ("ret", "dd", "n", "wr", "net_r", "pf", "win_streak", "loss_streak",
                                 "early70_r", "late30_r", "skipped", "risk_med", "risk_max")},
            "tp1_be": sum(p.get("tp1_then_breakeven", 0) for p in per.values()),
            "tp1_hit": sum(round((p.get("tp1_hit_rate") or 0) * (p.get("filled") or 0)) for p in per.values()),
            "per": per,
        }

    def line(name, x):
        calmar = x["ret"] / x["dd"] if x["dd"] else 0
        return (f"  {name:44s} ret {x['ret']:+8.1f}%  DD {x['dd']:5.1f}%  ret/DD {calmar:5.2f}  WR {x['wr']:4.0%}  PF {x['pf']:4.2f}"
                f"  netR {x['net_r']:+6.1f}  W-streak {x['win_streak']:2d}  L-streak {x['loss_streak']:2d}"
                f"  TP1->BE {x['tp1_be']:3d}/{x['tp1_hit']:3d}  first70% {x['early70_r']:+6.1f}R  last30% {x['late30_r']:+6.1f}R"
                f"  trades {x['n']} skipped {x['skipped']} risk med/max {x['risk_med']:.1f}/{x['risk_max']:.1f}%")

    cur = run({})
    print(f"\n== CURRENT SETTINGS as one account: {bal:,.0f}, each channel's own risk %, real lot sizing, compounding")
    print(line("CURRENT", cur))
    for t, p in cur["per"].items():
        print(f"      {t[:40]:40s} filled {p.get('filled', 0):3d}  WR {p.get('split_win_rate') or 0:4.0%}  netR {p.get('net_r_split') or 0:+6.1f}"
              f"  PF {p.get('profit_factor_split') or 0}  DD {p.get('max_dd_r') or 0}R  TP1->BE {p.get('tp1_then_breakeven', 0)}")

    grid = []
    exits = [("BE after TP1", {"be_after_tp": 1, "trail_ladder": False}),
             ("BE after TP2", {"be_after_tp": 2, "trail_ladder": False}),
             ("BE after TP3", {"be_after_tp": 3, "trail_ladder": False}),
             ("no auto BE", {"be_after_tp": 0, "trail_ladder": False}),
             ("ladder (TP1->BE, TPn->TPn-1)", {"be_after_tp": 0, "trail_ladder": True})]
    for en, eo in exits:
        for slf in (0.6, 0.75, 1.0):
            for sc in (None, "equal", "front", "back", "tp1"):
                o = {**eo, "sl_fraction": slf}
                if sc:
                    o["scheme"] = sc
                name = f"{en}, stop x{slf}, split {sc or 'current'}"
                grid.append((name, o, run(o)))
    grid.sort(key=lambda g: -(g[2]["ret"] / g[2]["dd"] if g[2]["dd"] else 0))
    print("\n== VARIATIONS, best return/drawdown first (top 15)")
    for name, o, x in grid[:15]:
        print(line(name, x))
    print("\n== the same exits on the CURRENT split and stop, side by side")
    for en, eo in exits:
        x = run(eo)
        print(line(en, x))
    top = grid[0]
    for off in (0.02, 0.05):
        x = run({**top[1], "be_offset_pct": off})
        print(line(f"best + BE offset {off}%", x))

    best_exit = grid[0][1]
    print(f"\n== LEGS x RISK % x CAPITAL with real lot sizing, exits of the best row ({grid[0][0]}) and of CURRENT")
    print("   (risk med/max = what the trades really risked, % of equity at entry: above the setting = min-lot floor)")
    for label, ex in (("CURRENT exits", {}), ("BEST exits", best_exit)):
        for legs in (1, 2, 3, 4, 0):
            for cap_ in sorted({500.0, 1000.0, round(bal, 2), 10000.0}):
                for rp in (1.0, 2.0, 3.0, 5.0):
                    for fl in (True, False):
                        m = money({**ex, "max_legs": legs}, cap_, rp, fl)
                        if not m["n"]:
                            continue
                        print(f"  {label:13s} legs {legs or 'all':>3} capital {cap_:>7,.0f} risk {rp:3.0f}% floor {'on ' if fl else 'off'}"
                              f" | ret {m['ret']:+9.1f}% DD {m['dd']:5.1f}% ret/DD {m['ret'] / m['dd'] if m['dd'] else 0:6.2f}"
                              f" WR {m['wr']:4.0%} W/L streak {m['win_streak']:2d}/{m['loss_streak']:2d} trades {m['n']:3d}"
                              f" skipped {m['skipped']:3d} risk med {m['risk_med']:4.1f}% max {m['risk_max']:5.1f}%")

    # 4. live: TP1 won, the rest closed at about zero
    print("\n== LIVE copied signals on this account (closed)")
    async with async_session() as s:
        orders = (await s.execute(select(CopyTradeOrder).where(CopyTradeOrder.status == "CLOSED")
                                  .order_by(CopyTradeOrder.created_at.desc()).limit(400))).scalars().all()
    by = defaultdict(list)
    for o in orders:
        by[o.signal_id].append(o)
    n = tp1_be = tp1_any = 0
    for sid, legs in by.items():
        legs.sort(key=lambda o: o.leg)
        nets = []
        for o in legs:
            c = await mt5ops.closed_deal(o.ticket) if o.ticket else None
            nets.append(c["net"] if c and c.get("net") is not None else None)
        if len(legs) < 2 or nets[0] is None:
            continue
        n += 1
        if nets[0] > 0:
            tp1_any += 1
            rest = [x for x in nets[1:] if x is not None]
            if rest and all(abs(x) <= max(2.0, 0.15 * abs(nets[0])) for x in rest):
                tp1_be += 1
    print(f"  signals with 2+ closed legs: {n}; leg 1 won: {tp1_any}; leg 1 won and every other leg closed at ~0: {tp1_be}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
