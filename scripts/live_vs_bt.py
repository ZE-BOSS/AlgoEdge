"""
scripts/live_vs_bt.py - how each strategy x symbol really traded on this instance, next to a backtest.

    cd /opt/algoedge/<inst>/app && PYTHONPATH=. ../venv/bin/python scripts/live_vs_bt.py [--days 30] [--run <id>]

Live side: closed trades in the `trades` table (one row per signal; R = risk_reward as booked), per
strategy x symbol: trades, win rate, sum R, PF, money, longest losing streak, first/last date.
Backtest side (--run, default the newest saved run on this instance): the same pairs over the SAME
calendar window when the run covers it, else over the whole run, per trade.
A pair the live account traded that the backtest never did (or the reverse) is listed too.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))


def stats(rs, money=None):
    w = [r for r in rs if r > 0.05]
    l_ = [r for r in rs if r < -0.05]
    bl = cl = 0
    for r in rs:
        cl = cl + 1 if r < -0.05 else 0
        bl = max(bl, cl)
    pf = sum(w) / -sum(l_) if l_ else (99.0 if w else 0.0)
    return {"n": len(rs), "wr": len(w) / max(1, len(w) + len(l_)), "sum": sum(rs), "pf": pf, "ls": bl,
            "money": sum(money) if money else None}


def norm(sym: str) -> str:
    s = (sym or "").upper().replace(" ", "")
    return {"WALLSTREET30": "US30", "USTECH100": "NAS100"}.get(s, s)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--run", default="")
    a = ap.parse_args()
    from sqlalchemy import select

    import bt_runs as B
    from backend.data.database import async_session
    from backend.data.models import Trade

    since = datetime.utcnow() - timedelta(days=a.days)
    async with async_session() as s:
        trades = (await s.execute(select(Trade).where(Trade.status == "CLOSED", Trade.exit_time >= since)
                                  .order_by(Trade.exit_time))).scalars().all()
    live = defaultdict(list)
    for t in trades:
        live[(t.strategy_id, norm(t.symbol))].append(t)
    runs = await B.load(days=60)
    r0 = next((r for r in runs if r.id.startswith(a.run)), None) if a.run else (runs[0] if runs else None)
    bt = defaultdict(list)
    window = ""
    if r0:
        run = (await B.load(ids=[r0.id]))[0]
        bts = sorted(run.trades, key=lambda t: t.exit_time)
        lo = min((t.exit_time for t in trades), default=None)
        same = [t for t in bts if lo and t.exit_time >= lo]
        use = same if len(same) >= 10 else bts
        window = (f"same window from {lo:%m-%d}" if use is same else "whole run") if bts else ""
        for t in use:
            bt[(t.strategy_id, norm(t.symbol))].append(t)
        print(f"backtest: {run.id[:8]} '{run.title}' ({window}, {len(use)} trades)")
    print(f"live: {len(trades)} closed trades in the last {a.days} days on this instance\n")
    print(f"{'strategy':28s} {'symbol':10s} | {'LIVE n':>6s} {'WR':>4s} {'sumR':>6s} {'PF':>5s} {'$':>9s} {'Lstk':>4s} "
          f"| {'BT n':>5s} {'WR':>4s} {'sumR':>6s} {'PF':>5s} {'Lstk':>4s} | verdict")
    keys = sorted(set(live) | set(bt), key=lambda k: (-len(live.get(k, [])), k))
    for k in keys:
        lv = live.get(k, [])
        L = stats([float(t.risk_reward or 0) for t in lv], [float(t.pnl or 0) for t in lv])
        bv = bt.get(k, [])
        Bs = stats([float(t.pnl_r or 0) for t in bv])
        if L["n"] >= 5 and Bs["n"] >= 5:
            gap = L["sum"] / L["n"] - Bs["sum"] / Bs["n"]
            verdict = ("matches" if abs(gap) < 0.25 else "live WORSE than backtest" if gap < 0 else "live better")
        elif L["n"] and not Bs["n"]:
            verdict = "not in the backtest"
        elif Bs["n"] and not L["n"]:
            verdict = "no live trades"
        else:
            verdict = "too few to compare"
        print(f"{k[0][:28]:28s} {k[1][:10]:10s} | {L['n']:6d} {L['wr']:4.0%} {L['sum']:+6.1f} {L['pf']:5.2f} "
              f"{(L['money'] or 0):+9,.0f} {L['ls']:4d} | {Bs['n']:5d} {Bs['wr']:4.0%} {Bs['sum']:+6.1f} {Bs['pf']:5.2f} "
              f"{Bs['ls']:4d} | {verdict}")
    reasons = defaultdict(int)
    for t in trades:
        reasons[(t.exit_reason or "?").upper()] += 1
    print(f"\nlive exit reasons: {dict(reasons)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
