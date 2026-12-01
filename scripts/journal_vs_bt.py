"""
scripts/journal_vs_bt.py - the live and demo trade journals next to the backtests saved on DEMO.

    scripts/r.sh demo journal_vs_bt.py [--days 30] [--risk 5] [--bt-days 120]

Run under the demo instance (that is where backtests are saved). The live journal is read from the live
instance's own database (its DATABASE_URL in /opt/algoedge/live/instance.env), read-only.

Journal side: closed trades grouped into signals (legs of one signal share a group_id), per strategy x
symbol: signals, win rate, profit factor (money), average result as % of the balance it opened on, and
that in R at --risk % per signal.
Backtest side: for each strategy x symbol, the NEWEST saved demo run that traded it (single or portfolio),
its trades over the same dates as the journal when the run covers them (>= 5 signals), else the whole run.
"""
from __future__ import annotations

import argparse
import asyncio
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def norm(sym: str) -> str:
    """One name per market across brokers: Exness XAUUSDm / USTECm, Deriv 'US Tech 100' -> XAUUSD / NAS100."""
    raw = (sym or "").strip()
    raw = re.sub(r"(\.m|m|\.a|_i|#)$", "", raw) if re.search(r"[A-Z0-9](\.m|m|\.a|_i|#)$", raw) else raw
    s = raw.upper().replace(" ", "")
    return {"WALLSTREET30": "US30", "USTECH100": "NAS100", "USTEC": "NAS100", "USSP500": "US500",
            "SPX500": "US500"}.get(s, s)


def env_url(inst: str) -> str | None:
    for p in (Path(f"/opt/algoedge/{inst}/instance.env"), Path(f"/opt/algoedge/{inst}/app/.env")):
        url = _url_in(p, inst)
        if url:
            return url
    return None


def _url_in(p: Path, inst: str) -> str | None:
    try:
        for line in p.read_text().splitlines():
            if line.startswith("DATABASE_URL="):
                url = line.split("=", 1)[1].strip().strip('"').strip("'")
                # a relative SQLite path is relative to THAT instance's app dir, not ours
                m = re.match(r"^(sqlite(?:\+\w+)?:///)(?!/)(.*)$", url)
                if m:
                    url = m.group(1) + str((Path(f"/opt/algoedge/{inst}/app") / m.group(2)).resolve())
                return url
    except OSError:
        return None
    return None


def stats(sig):
    """sig: list of (pnl, pct, r). Win/loss by money."""
    if not sig:
        return {"n": 0, "wr": 0.0, "pf": 0.0, "pct": 0.0, "r": 0.0, "ls": 0, "money": 0.0}
    w = [p for p, _, _ in sig if p > 0]
    lo = [p for p, _, _ in sig if p < 0]
    ls = cur = 0
    for p, _, _ in sig:
        cur = cur + 1 if p < 0 else 0
        ls = max(ls, cur)
    return {"n": len(sig), "wr": len(w) / len(sig), "pf": (sum(w) / -sum(lo)) if lo else (99.0 if w else 0.0),
            "pct": sum(x for _, x, _ in sig) / len(sig), "r": sum(r for _, _, r in sig) / len(sig), "ls": ls,
            "money": sum(p for p, _, _ in sig)}


async def journal(session_maker, since, risk):
    from sqlalchemy import select
    from backend.data.models import Trade
    async with session_maker() as s:
        rows = (await s.execute(select(Trade).where(Trade.status == "CLOSED", Trade.exit_time >= since)
                                .order_by(Trade.entry_time))).scalars().all()
    groups = defaultdict(list)
    for t in rows:
        groups[t.group_id or f"t{t.id}"].append(t)
    out = defaultdict(list)
    first = None
    for legs in groups.values():
        t0 = min(legs, key=lambda x: x.entry_time or x.exit_time)
        pnl = sum(float(x.pnl or 0) for x in legs)
        bb = float(t0.balance_before or 0)
        pct = pnl / bb * 100 if bb > 0 else 0.0
        out[(t0.strategy_id, norm(t0.symbol))].append((t0.entry_time, pnl, pct, pct / risk))
        first = min(first, t0.entry_time) if first and t0.entry_time else (first or t0.entry_time)
    return out, len(rows), first


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--risk", type=float, default=5.0, help="risk %% per signal, to express journal results in R")
    ap.add_argument("--bt-days", type=int, default=120, help="backtests saved within this many days")
    ap.add_argument("--instances", default="live,demo")
    a = ap.parse_args()
    from sqlalchemy import func, select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from backend.data.database import async_session
    from backend.data.models import BacktestRun, BacktestTrade

    since = datetime.utcnow() - timedelta(days=a.days)
    journals = {}
    for inst in [x.strip() for x in a.instances.split(",") if x.strip()]:
        url = env_url(inst)
        print(f"{inst} journal: {(url or 'this instance').split('///')[-1]}")
        if inst == "demo" or not url:
            sm = async_session
        else:
            eng = create_async_engine(url)
            sm = async_sessionmaker(eng, expire_on_commit=False)
        journals[inst] = await journal(sm, since, a.risk)

    # newest demo run per strategy x symbol
    async with async_session() as s:
        runs = {r.id: r for r in (await s.execute(select(BacktestRun).where(
            BacktestRun.created_at >= datetime.utcnow() - timedelta(days=a.bt_days)))).scalars().all()}
        have = (await s.execute(select(BacktestTrade.backtest_id, BacktestTrade.strategy_id, BacktestTrade.symbol,
                                       func.count()).where(BacktestTrade.backtest_id.in_(list(runs)))
                                .group_by(BacktestTrade.backtest_id, BacktestTrade.strategy_id, BacktestTrade.symbol))).all()
    best = {}
    for rid, sid, sym, n in have:
        run = runs[rid]
        k = (sid or run.strategy_id, norm(sym))
        if k not in best or run.created_at > runs[best[k]].created_at:
            best[k] = rid
    keys = set()
    for j, _, _ in journals.values():
        keys |= set(j)
    print(f"== journals: last {a.days} days ({', '.join(f'{i}: {n} legs' for i, (_, n, _) in journals.items())}); "
          f"R = result as % of balance / {a.risk:g}%; backtests: newest demo run per pair saved in the last {a.bt_days} days\n")
    hdr = f"{'n':>4s} {'WR':>4s} {'PF':>5s} {'%/sig':>6s} {'R':>6s} {'Lstk':>4s}"
    print(f"{'strategy':26s} {'symbol':10s} | {'LIVE ' + hdr} | {'DEMO ' + hdr} | {'BACKTEST ' + hdr} run")
    for k in sorted(keys, key=lambda k: -sum(len(j.get(k, [])) for j, _, _ in journals.values())):
        cells = []
        lo_t = None
        for inst in ("live", "demo"):
            sig = (journals.get(inst, ({}, 0, None))[0]).get(k, [])
            if sig:
                lo_t = min(lo_t, sig[0][0]) if lo_t else sig[0][0]
            st = stats([(p, pc, r) for _, p, pc, r in sig])
            cells.append(f"{st['n']:4d} {st['wr']:4.0%} {st['pf']:5.2f} {st['pct']:+6.2f} {st['r']:+6.2f} {st['ls']:4d}"
                         if st["n"] else f"{'-':>4s} {'':4s} {'':5s} {'':6s} {'':6s} {'':4s}")
        rid = best.get(k)
        btc, note = f"{'-':>4s} {'':4s} {'':5s} {'':6s} {'':6s} {'':4s}", "no saved backtest"
        if rid:
            async with async_session() as s:
                tr = (await s.execute(select(BacktestTrade).where(BacktestTrade.backtest_id == rid)
                                      .order_by(BacktestTrade.entry_time))).scalars().all()
            sigs = defaultdict(list)
            for t in tr:
                if (t.strategy_id or runs[rid].strategy_id, norm(t.symbol)) == k:
                    sigs[t.entry_time].append(t)
            rows = []
            for et, legs in sorted(sigs.items(), key=lambda x: x[0]):
                pnl = sum(float(x.pnl or 0) for x in legs)
                bb = float(legs[0].balance_before or 0)
                rows.append((et, pnl, pnl / bb * 100 if bb > 0 else 0.0, sum(float(x.pnl_r or 0) for x in legs)))
            same = [x for x in rows if lo_t and x[0] and x[0] >= lo_t]
            use = same if len(same) >= 5 else rows
            st = stats([(p, pc, r) for _, p, pc, r in use])
            btc = f"{st['n']:4d} {st['wr']:4.0%} {st['pf']:5.2f} {st['pct']:+6.2f} {st['r']:+6.2f} {st['ls']:4d}"
            run = runs[rid]
            note = (f"{rid[:8]} {run.created_at:%m-%d} '{(run.title or '')[:22]}' "
                    f"{'same dates' if use is same else 'whole run'}")
        print(f"{k[0][:26]:26s} {k[1][:10]:10s} | {'':5s}{cells[0]} | {'':5s}{cells[1]} | {'':9s}{btc} {note}")
    # live vs demo, signal by signal: they trade the same strategies, so a demo signal with no live
    # signal within 15 minutes (or the reverse) is a parity gap
    if "live" in journals and "demo" in journals:
        print("\n== signals on one account but not the other (entry within 15 min = same signal)")
        jl, jd = journals["live"][0], journals["demo"][0]
        for k in sorted(set(jl) | set(jd)):
            L, D = jl.get(k, []), jd.get(k, [])
            for name, mine, other in (("demo only", D, L), ("live only", L, D)):
                for et, pnl, pct, _ in mine:
                    if not any(o[0] and et and abs((o[0] - et).total_seconds()) <= 900 for o in other):
                        print(f"  {name:9s} {k[0][:24]:24s} {k[1][:10]:10s} {et:%m-%d %H:%M} {pct:+6.2f}% (${pnl:+,.0f})")
            for et, pnl, pct, _ in L:
                twin = next((o for o in D if o[0] and et and abs((o[0] - et).total_seconds()) <= 900), None)
                if twin and (pnl > 0) != (twin[1] > 0):
                    print(f"  DIFFERENT {k[0][:24]:24s} {k[1][:10]:10s} {et:%m-%d %H:%M} live {pct:+6.2f}% vs demo {twin[2]:+6.2f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
