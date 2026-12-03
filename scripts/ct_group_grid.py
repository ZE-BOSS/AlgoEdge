"""
scripts/ct_group_grid.py - the best copy settings for EACH signal group on its own, and which groups to drop.

    cd /opt/algoedge/<inst>/app && PYTHONPATH=. ../venv/bin/python scripts/ct_group_grid.py [--days 120]
        [--source db|cache|both] [--all] [--json out.json]

For every channel (enabled ones; --all for every channel, also those switched off):
  * its messages: what the copier stored (db), the app backtester's Telegram download (cache, any age),
    or both merged
  * every combination of
        exits : breakeven after TP1 / TP2 / TP3, never, the ladder (TP1->BE, TPn->TPn-1)
        legs  : 1 (the farthest target only), 2, 3, 4, every target
        split : equal, front-loaded, back-loaded (20/30/50)
        stop  : the provider's stop, or 25% tighter (the lot is sized to it, so the money risk is the same)
        zone  : for channels that post entry zones - limit orders spread through the zone as live places
                them (unfilled legs cancelled at TP1), the rest at market once the first fills, or every leg
                at market at once
    replayed on M1 bars and run as an account of its own with the live lot sizing (min lot, step,
    min-lot floor) at 5% risk per signal
  * the winner by return / max drawdown among rows whose result is positive in BOTH halves of the
    period (a setting that only worked once is not picked), with WR, PF, streaks, TP1->breakeven count
  * the risk % (1-5) that keeps the group's own drawdown under 15% with the winning setting
  * a verdict: KEEP, or DROP (net R <= 0 with every setting, profit factor under 1.2 at its best, or
    fewer than 6 signals in the period - too few to trust)
--json writes the recommended per-channel rules for ct_apply_groups.py.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
UTC = timezone.utc

EXITS = [("BE@TP1", {"be_after_tp": 1, "trail_ladder": False}),
         ("BE@TP2", {"be_after_tp": 2, "trail_ladder": False}),
         ("BE@TP3", {"be_after_tp": 3, "trail_ladder": False}),
         ("noBE", {"be_after_tp": 0, "trail_ladder": False}),
         ("ladder", {"be_after_tp": 0, "trail_ladder": True})]
LEGS = (1, 2, 3, 4, 0)
SPLITS = {"equal": None, "front": [50, 30, 20], "back": [20, 30, 50]}
STOPS = (1.0, 0.75)
# how an entry ZONE is taken (only differs for signals that give a zone)
ZONES = [("zone-layer", {"zone_entry": "layer", "on_first_fill": "keep"}),        # live default: limits through the zone
         ("zone-1stfill-mkt", {"zone_entry": "layer", "on_first_fill": "market"}),  # the rest at market at the first fill
         ("zone-market", {"zone_entry": "market", "on_first_fill": "keep"})]        # every leg at market at once
MAX_DD = 15.0


def streaks(rs):
    bw = bl = cw = cl = 0
    for r in rs:
        if r > 0:
            cw, cl = cw + 1, 0
        elif r < 0:
            cl, cw = cl + 1, 0
        else:
            cw = cl = 0
        bw, bl = max(bw, cw), max(bl, cl)
    return bw, bl


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=120)
    ap.add_argument("--source", choices=("db", "cache", "both"), default="both")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--balance", type=float, default=0.0)
    ap.add_argument("--json", default="")
    ap.add_argument("--match", default="", help="only channels whose title contains this")
    ap.add_argument("--ignore", default="", help="follow-up kinds NOT followed, e.g. BREAKEVEN or BREAKEVEN,CLOSE")
    a = ap.parse_args()

    import backend  # noqa: F401  (installs the MT5 bridge on Linux)
    import MetaTrader5 as _mt5
    from sqlalchemy import select

    from backend.mt5.executor import run_mt5
    await run_mt5(_mt5.initialize)
    from backend.copytrade import backtest as bt
    from backend.copytrade import mt5ops
    from backend.copytrade.models import CopyTradeChannel, CopyTradeSettings, CopyTradeSignal
    from backend.copytrade.replay import _weights, replay
    from backend.copytrade.rules import floor_split, loss_per_lot, merge_rules, resolve_symbol, split_volume
    from backend.data.database import async_session

    async with async_session() as s:
        users = (await s.execute(select(CopyTradeSettings))).scalars().all()
        q = select(CopyTradeChannel)
        if not a.all:
            q = q.where(CopyTradeChannel.enabled.is_(True))
        chans = (await s.execute(q)).scalars().all()
    names = await mt5ops.available_symbols()
    bal = a.balance or float(((await mt5ops.account_summary()) or {}).get("balance") or 10000.0)
    since = datetime.now(UTC) - timedelta(days=a.days)
    start = since - timedelta(days=1)
    bars, spreads, specs = {}, {}, {}
    print(f"== per-group optimisation, last {a.days} days, account {bal:,.0f}, source {a.source}, M1 replays")

    out_rules = {}
    summary = []
    if a.match:
        chans = [c for c in chans if a.match.lower() in (c.title or "").lower()]
    for ch in chans:
        st_ = next((u for u in users if u.user_id == ch.user_id), None)
        rules = merge_rules(st_.rules if st_ else None, ch.rules)
        base = bt.settings_from_rules(rules)
        for k in filter(None, a.ignore.upper().split(",")):
            base["follow"][k.strip()] = False
        msgs = {}
        if a.source in ("db", "both"):
            async with async_session() as s2:
                ms = (await s2.execute(select(CopyTradeSignal).where(
                    CopyTradeSignal.channel_id == ch.id, CopyTradeSignal.created_at >= since.replace(tzinfo=None))
                    .order_by(CopyTradeSignal.msg_id))).scalars().all()
            for m in ms:
                msgs[int(m.msg_id)] = {"id": int(m.msg_id), "date": m.created_at.replace(tzinfo=UTC).isoformat(),
                                       "text": m.text or "", "reply_to": int(m.reply_to) if m.reply_to else None,
                                       "from_admin": True}
        if a.source in ("cache", "both"):
            p = bt._cache_path(ch.chat_id)
            if p.exists():
                try:
                    for m in json.loads(p.read_text()).get("messages") or []:
                        if datetime.fromisoformat(m["date"]) >= since:
                            msgs[int(m["id"])] = m          # Telegram's own copy (sender flags) wins
                except Exception as e:  # noqa: BLE001
                    print(f"  {ch.title}: bad cache file ({e})")
        sigs = bt.messages_to_signals(sorted(msgs.values(), key=lambda m: m["id"]), base["only_admins"], base["follow"])
        items = []
        for x in sigs:
            sym = resolve_symbol(str(x.symbol).upper(), names, rules) or None
            if sym and sym not in bars:
                bars[sym] = await bt.load_m1(sym, start)
                spreads[sym] = await bt.spread_price(sym) if bars[sym] else 0.0
                specs[sym] = await mt5ops.symbol_spec(sym) if bars[sym] else None
            if sym and bars.get(sym) and specs.get(sym):
                items.append((x, bars[sym], spreads[sym], specs[sym]))
        title = ch.title or str(ch.chat_id)
        days_seen = (max(m["date"] for m in msgs.values())[:10] + " .. " + min(m["date"] for m in msgs.values())[:10]) if msgs else "-"
        rows = []

        has_zone = any(x.zone_lo is not None for x, *_ in items)
        cache: dict = {}

        def replays(cfg):
            key = (cfg["sl_fraction"], cfg["be_after_tp"], cfg["trail_ladder"], cfg["max_legs"], cfg["zone_entry"],
                   cfg["on_first_fill"], json.dumps(cfg["scheme"]) if cfg["zone_entry"] == "layer" else "")
            if key not in cache:
                cache[key] = [(replay(x, b, cfg["sl_fraction"], cfg["scheme"], cfg["be_after_tp1"], sp, cfg["chase_rule"],
                                      cfg["tol_pct"], cfg["skip_if_tp1_passed"], **bt._exit_kw(cfg)), spec, sp)
                              for x, b, sp, spec in items]
            return cache[key]

        def sim(over: dict, rpct: float):
            cfg = bt.settings_from_rules(rules, over)
            evs = []
            for r, spec, sp in replays(cfg):
                if r.status != "FILLED" or not r.leg_r:
                    continue
                evs.append((r.fill_t, 1, id(r), r, spec, sp))
                evs.append((max(r.exit_t or r.fill_t, r.fill_t), 0, id(r), r, spec, sp))
            evs.sort(key=lambda e: (e[0], e[1]))
            eq = peak = bal
            dd = 0.0
            openp, res, rr, tp1be = {}, [], [], 0
            cap = int(cfg.get("max_open") or 0)
            for t, is_open, k, r, spec, sp in evs:
                if is_open:
                    if cap and len(openp) >= cap:
                        continue
                    lpl = loss_per_lot(r.entry, r.entry - r.risk_px, spec)
                    if lpl <= 0:
                        continue
                    budget = eq * rpct / 100.0
                    wts = r.weights if r.leg_filled else _weights(cfg["scheme"], len(r.leg_r))
                    vols = split_volume(budget / lpl, wts, spec)
                    if len(vols) < len(r.leg_r):
                        vols = floor_split(budget / lpl, wts, spec) if rules.get("min_lot_floor", True) else []
                    if not vols or len(vols) < len(r.leg_r):
                        continue
                    cost = sp / r.risk_px if r.risk_px else 0
                    fill = r.leg_filled or [True] * len(vols)            # only filled legs pay the spread
                    pnl = sum(v * lr for v, lr in zip(vols, r.leg_r)) * lpl - sum(v for v, f in zip(vols, fill) if f) * lpl * cost
                    openp[k] = (pnl, sum(v * lr for v, lr in zip(vols, r.leg_r)) / sum(vols) - cost,
                                r.tp1_hit and r.exit_reason == "breakeven stop")
                    continue
                if k not in openp:
                    continue
                pnl, r_eff, be = openp.pop(k)
                eq += pnl
                res.append(pnl)
                rr.append(r_eff)
                tp1be += bool(be)
                peak = max(peak, eq)
                dd = max(dd, (peak - eq) / peak * 100 if peak > 0 else 0)
            half = len(rr) // 2
            gains, losses = sum(p for p in res if p > 0), -sum(p for p in res if p < 0)
            w, l = sum(p > 0 for p in res), sum(p < 0 for p in res)
            sw, sl_ = streaks(res)
            return {"ret": (eq / bal - 1) * 100, "dd": dd, "n": len(res), "wr": w / max(1, w + l),
                    "pf": gains / losses if losses else (99.0 if gains else 0.0), "net_r": sum(rr),
                    "h1": sum(rr[:half]), "h2": sum(rr[half:]), "ws": sw, "ls": sl_, "tp1be": tp1be}

        cur = sim({}, float(rules.get("risk_pct") or 5.0))
        zones = ZONES if has_zone else [("no-zones", {"zone_entry": "layer", "on_first_fill": "keep"})]
        for zn, zo in zones:
            for en, eo in EXITS:
                for legs in LEGS:
                    for sn, sw_ in SPLITS.items():
                        for slf in STOPS:
                            o = {**eo, **zo, "max_legs": legs, "sl_fraction": slf, "scheme": sw_ or "equal"}
                            m = sim(o, 5.0)
                            rows.append((f"{en} legs {legs or 'all'} split {sn} stop x{slf} {zn}", o, m))
        robust = [r for r in rows if r[2]["n"] >= 4 and r[2]["h1"] > 0 and r[2]["h2"] > 0]
        pool = robust or rows
        top = max(pool, key=lambda r: (r[2]["ret"] / max(r[2]["dd"], 1.0), r[2]["ret"]))
        # balanced: the same score, among settings that win at least 70% (then 60%) of their trades -
        # a steadier curve and longer winning streaks for a little less return
        best = top
        for floor_wr in (0.7, 0.6):
            cand = [r for r in pool if r[2]["wr"] >= floor_wr and r[2]["net_r"] > 0]
            if cand:
                best = max(cand, key=lambda r: (r[2]["ret"] / max(r[2]["dd"], 1.0), r[2]["ret"]))
                break
        # the risk % that keeps this group's own drawdown under MAX_DD with the best setting
        risk_ok = 1.0
        for rp in (1.0, 2.0, 3.0, 4.0, 5.0):
            if sim(best[1], rp)["dd"] <= MAX_DD:
                risk_ok = rp
        bm = best[2]
        any_pos = any(r[2]["net_r"] > 0 for r in rows)
        reasons = []
        if len(items) < 6:
            reasons.append(f"only {len(items)} signals")
        if not any_pos:
            reasons.append("loses with every setting")
        elif bm["pf"] < 1.2:
            reasons.append(f"PF {bm['pf']:.2f} at its best")
        if not robust:
            reasons.append("no setting positive in both halves")
        verdict = "DROP" if reasons else "KEEP"
        print(f"\n######## {title} | enabled {ch.enabled} | signals {len(items)} | messages {days_seen}")
        print(f"  zone signals: {sum(1 for x, *_ in items if x.zone_lo is not None)} of {len(items)}; "
              f"live zone rule: {rules.get('zone_entry')}/{rules.get('on_first_fill')}")
        print(f"  CURRENT ({rules.get('risk_pct')}%): ret {cur['ret']:+7.1f}% DD {cur['dd']:5.1f}% WR {cur['wr']:4.0%} "
              f"PF {cur['pf']:5.2f} netR {cur['net_r']:+6.1f} W/L streak {cur['ws']}/{cur['ls']} trades {cur['n']} TP1->BE {cur['tp1be']}")
        for name, o, m in sorted(pool, key=lambda r: -(r[2]["ret"] / max(r[2]["dd"], 1.0)))[:5]:
            print(f"  {name:62s} ret {m['ret']:+7.1f}% DD {m['dd']:5.1f}% WR {m['wr']:4.0%} PF {m['pf']:5.2f} "
                  f"netR {m['net_r']:+6.1f} (halves {m['h1']:+.1f}/{m['h2']:+.1f}) W/L {m['ws']}/{m['ls']} n {m['n']} TP1->BE {m['tp1be']}")
        by_exit = defaultdict(list)
        for name, o, m in rows:
            by_exit[name.split()[0]].append(m["net_r"])
        print("  best netR per exit: " + ", ".join(f"{k} {max(v):+.1f}R" for k, v in by_exit.items()))
        by_legs = defaultdict(list)
        for name, o, m in rows:
            by_legs[name.split()[2]].append(m["net_r"])
        print("  best netR per legs: " + ", ".join(f"{k} {max(v):+.1f}R" for k, v in by_legs.items()))
        if has_zone:
            by_zone = defaultdict(list)
            for name, o, m in rows:
                by_zone[name.split()[-1]].append(m)
            print("  best per zone entry: " + ", ".join(
                f"{k} netR {max(v, key=lambda m: m['net_r'])['net_r']:+.1f} (ret/DD "
                f"{max(m['ret'] / max(m['dd'], 1.0) for m in v):.1f})" for k, v in by_zone.items()))
        tm = top[2]
        print(f"  best ret/DD : {top[0]:62s} ret {tm['ret']:+7.1f}% DD {tm['dd']:5.1f}% WR {tm['wr']:4.0%} netR {tm['net_r']:+6.1f} W/L {tm['ws']}/{tm['ls']}")
        print(f"  balanced    : {best[0]:62s} ret {bm['ret']:+7.1f}% DD {bm['dd']:5.1f}% WR {bm['wr']:4.0%} netR {bm['net_r']:+6.1f} W/L {bm['ws']}/{bm['ls']}")
        print(f"  => {verdict}{' (' + '; '.join(reasons) + ')' if reasons else ''}: {best[0]}, risk {risk_ok:.0f}%")
        rec = {"be_after_tp": best[1]["be_after_tp"], "trail_ladder": best[1]["trail_ladder"],
               "max_legs": best[1]["max_legs"] or 10, "sl_fraction": best[1]["sl_fraction"],
               "split_weights": SPLITS[best[0].split("split ")[1].split()[0]] or [], "risk_pct": risk_ok,
               "zone_entry": best[1]["zone_entry"], "on_first_fill": best[1]["on_first_fill"]}
        out_rules[str(ch.id)] = {"title": title, "verdict": verdict, "reasons": reasons, "rules": rec,
                                 "most_return": top[0], "balanced": best[0],
                                 "best": {k: round(v, 3) if isinstance(v, float) else v for k, v in bm.items()},
                                 "current": {k: round(v, 3) if isinstance(v, float) else v for k, v in cur.items()}}
        summary.append((title, verdict, best[0], risk_ok, bm, cur, len(items)))

    print("\n== SUMMARY (balanced setting per group, at the risk % that keeps its own DD under 15%)")
    for title, verdict, name, rk, bm, cur, n in sorted(summary, key=lambda x: (x[1] != "KEEP", -x[4]["net_r"])):
        print(f"  {verdict:4s} {title[:30]:30s} n {n:3d} | {name:62s} risk {rk:.0f}% | netR {bm['net_r']:+6.1f} "
              f"(now {cur['net_r']:+6.1f}) WR {bm['wr']:4.0%} PF {bm['pf']:5.2f}")
    if a.json:
        Path(a.json).write_text(json.dumps(out_rules, indent=1, default=str))
        print(f"wrote {a.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
