"""
scripts/portfolio_months.py - a saved portfolio backtest month by month, per strategy x symbol, and what-if
re-weightings of the same trades. Read-only.

    scripts/r.sh demo portfolio_months.py <run id or prefix>

Per strategy x symbol and month: trades, wins, R, money P&L as booked in the run, that money as a % of the
account at the start of the month, and the month's worst drawdown inside that slot (R and money).
Portfolio per month: R, money, return %, worst drawdown % (from the run's balance after each trade).
What-ifs: the run's own trades (their R) replayed with other risk sizes / slot sets / caps, each trade risking a
fixed % of the balance at its entry, balance updated at its exit - the same compounding the run used.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
FADED = {"AV_DowAbsorptionZone_v1", "AV_NasdaqPrevDayDoji_v1", "AV_SilverAbsorbFlip_v1", "AV_NikkeiTrendEngulf_v1",
         "RQ_NQPrecision_v1"}
GOLD = {"XAUUSD"}
SHORT = {"AV_DowAbsorptionZone_v1": "DowAbsorb", "AV_DowBigTradePin_v1": "DowBigPin", "AV_GoldenEngulfFlip_v1": "GoldEngulf",
         "AV_NasdaqPrevDayDoji_v1": "NasDoji", "AV_NikkeiTrendEngulf_v1": "Nikkei@Gold", "AV_SilverAbsorbFlip_v1": "SilverAbs",
         "QL_DipBuy_v1": "DipBuyV90", "RQ_NQPrecision_v1": "NQPrec@Gold", "VWAP_v1": "VWAP"}


def name(s, sym):
    n = SHORT.get(s, s)
    return f"{n} {'Gold' if sym == 'XAUUSD' else 'Nas' if 'Tech' in sym else ''}".strip() if s == "VWAP_v1" else n


def month(t: datetime) -> str:
    return t.strftime("%Y-%m")


def dd_of(seq):
    eq = peak = dd = 0.0
    for x in seq:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return dd


def simulate(trades, risk_of, start_bal=3000.0, max_open=None, max_gold_open=None, day_stop_r=None):
    """trades: dicts with t0, t1 (epoch), R, s (strategy), sym. risk_of(trade) -> % risk or 0 (skip).
    Returns final, max DD %, monthly returns %, taken count."""
    ev = []
    for i, t in enumerate(trades):
        ev.append((t["t0"], 1, i))
        ev.append((t["t1"], 0, i))
    ev.sort()
    bal = peak = start_bal
    mdd = 0.0
    open_ = {}
    day_r = defaultdict(float)
    mon_start, mon_pnl = {}, defaultdict(float)
    taken = 0
    for ts, kind, i in ev:
        t = trades[i]
        m = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m")
        mon_start.setdefault(m, bal)
        if kind == 1:
            pct = risk_of(t)
            if pct <= 0:
                continue
            if max_open is not None and len(open_) >= max_open:
                continue
            if max_gold_open is not None and t["sym"] in GOLD and sum(1 for j in open_ if trades[j]["sym"] in GOLD) >= max_gold_open:
                continue
            d = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
            if day_stop_r is not None and day_r[d] <= -day_stop_r:
                continue
            open_[i] = bal * pct / 100.0
            taken += 1
        elif i in open_:
            risk = open_.pop(i)
            pnl = risk * t["R"]
            bal += pnl
            d = datetime.fromtimestamp(t["t0"], timezone.utc).strftime("%Y-%m-%d")
            day_r[d] += t["R"]
            mon_pnl[m] += pnl
            peak = max(peak, bal)
            mdd = max(mdd, (peak - bal) / peak * 100)
    months = {m: 100 * mon_pnl[m] / mon_start[m] for m in sorted(mon_start)}
    return bal, mdd, months, taken


async def main_async(a):
    from dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env")
    from sqlalchemy import select

    from backend.data.database import async_session
    from backend.data.models import BacktestRun, BacktestTrade
    async with async_session() as db:
        run = (await db.execute(select(BacktestRun).where(BacktestRun.id.like(a.run + "%")))).scalars().first()
        if run is None:                                 # or by title, newest first
            run = (await db.execute(select(BacktestRun).where(BacktestRun.title.ilike(f"%{a.run}%"))
                                    .order_by(BacktestRun.created_at.desc()))).scalars().first()
        rows = list((await db.execute(select(BacktestTrade).where(BacktestTrade.backtest_id == run.id)
                                      .order_by(BacktestTrade.exit_time))).scalars())
    snap = json.loads(run.params_snapshot or "{}")
    first = min((t for t in rows if t.entry_time is not None and t.balance_before), key=lambda t: t.entry_time, default=None)
    start_bal = float(snap.get("initial_balance") or (first.balance_before if first else 10000))
    if not snap.get("risk_per_trade_pct"):
        snap["risk_per_trade_pct"] = a.risk
    print(f"######## {run.title} ({run.id[:8]}) {run.start_date:%Y-%m-%d}..{run.end_date:%Y-%m-%d}: {len(rows)} trades, "
          f"risk {snap.get('risk_per_trade_pct')}% of the balance per trade, start ${start_bal:,.0f}")
    tr = []
    for t in rows:
        if t.entry_time is None or t.exit_time is None:
            continue
        tr.append({"s": t.strategy_id, "sym": t.symbol, "t0": t.entry_time.replace(tzinfo=timezone.utc).timestamp(),
                   "t1": t.exit_time.replace(tzinfo=timezone.utc).timestamp(), "R": float(t.pnl_r or 0),
                   "pnl": float(t.pnl or 0), "b0": t.balance_before, "b1": t.balance_after,
                   "m": month(t.exit_time)})
    print("  balances seen by the first trades (one book per slot, or one shared account?):")
    for t in sorted(rows, key=lambda t: t.entry_time or datetime.max)[:8]:
        print(f"    {t.entry_time:%m-%d %H:%M} {name(t.strategy_id, t.symbol):12s} before {t.balance_before} after {t.balance_after} pnl {t.pnl}")
    # account at the start of each month (from the run's own balances, by exit order)
    by_exit = sorted(tr, key=lambda x: x["t1"])
    mstart, mend = {}, {}
    bal = start_bal
    peak = start_bal
    mdd_m = defaultdict(float)
    for x in by_exit:
        mstart.setdefault(x["m"], bal)
        bal = bal + x["pnl"]
        mend[x["m"]] = bal
        peak = max(peak, bal)
        mdd_m[x["m"]] = max(mdd_m[x["m"]], (peak - bal) / peak * 100)
    months = sorted(mstart)
    slots = sorted({(x["s"], x["sym"]) for x in tr}, key=lambda k: name(*k))

    print("\n######## PORTFOLIO by month")
    print(f"  {'month':8s} {'trades':>6s} {'R':>7s} {'P&L $':>14s} {'return':>8s} {'worst DD in month':>18s} {'balance end':>14s}")
    for m in months:
        xs = [x for x in tr if x["m"] == m]
        print(f"  {m:8s} {len(xs):6d} {sum(x['R'] for x in xs):+7.1f} {sum(x['pnl'] for x in xs):+14,.0f} "
              f"{100 * sum(x['pnl'] for x in xs) / mstart[m]:+7.1f}% {mdd_m[m]:17.1f}% {mend[m]:14,.0f}")

    print("\n######## R per strategy x month (sum of R; trades in brackets)")
    print("  " + f"{'slot':12s}" + "".join(f"{m[5:]:>11s}" for m in months) + f"{'TOTAL':>10s}")
    for k in slots:
        cells = []
        for m in months:
            xs = [x["R"] for x in tr if (x["s"], x["sym"]) == k and x["m"] == m]
            cells.append(f"{sum(xs):+6.1f}({len(xs):2d})" if xs else f"{'.':>11s}")
        tot = [x["R"] for x in tr if (x["s"], x["sym"]) == k]
        print("  " + f"{name(*k):12s}" + "".join(f"{c:>11s}" for c in cells) + f"{sum(tot):+10.1f}")

    print("\n######## Return per strategy x month (its P&L as % of the account at the start of the month)")
    print("  " + f"{'slot':12s}" + "".join(f"{m[5:]:>8s}" for m in months))
    for k in slots:
        cells = []
        for m in months:
            xs = [x["pnl"] for x in tr if (x["s"], x["sym"]) == k and x["m"] == m]
            cells.append(f"{100 * sum(xs) / mstart[m]:+7.1f}" if xs else f"{'.':>7s}")
        print("  " + f"{name(*k):12s}" + "".join(f"{c:>8s}" for c in cells))

    print("\n######## Money P&L per strategy x month ($, as booked in the compounding run)")
    print("  " + f"{'slot':12s}" + "".join(f"{m[5:]:>10s}" for m in months) + f"{'TOTAL':>12s}")
    for k in slots:
        cells = []
        for m in months:
            xs = [x["pnl"] for x in tr if (x["s"], x["sym"]) == k and x["m"] == m]
            cells.append(f"{sum(xs):+,.0f}" if xs else ".")
        tot = sum(x["pnl"] for x in tr if (x["s"], x["sym"]) == k)
        print("  " + f"{name(*k):12s}" + "".join(f"{c:>10s}" for c in cells) + f"{tot:+12,.0f}")

    print("\n######## Worst drawdown inside each slot per month (R) and over the whole run")
    print("  " + f"{'slot':12s}" + "".join(f"{m[5:]:>6s}" for m in months) + f"{'RUN':>7s} {'worst month':>12s} {'losing months':>14s}")
    for k in slots:
        cells, worst, lm = [], (None, 0.0), 0
        for m in months:
            xs = [x["R"] for x in sorted(tr, key=lambda x: x["t1"]) if (x["s"], x["sym"]) == k and x["m"] == m]
            d = dd_of(xs)
            cells.append(f"{d:5.1f}" if xs else f"{'.':>5s}")
            if xs and sum(xs) < worst[1]:
                worst = (m[5:], sum(xs))
            lm += 1 if xs and sum(xs) < 0 else 0
        allx = [x["R"] for x in sorted(tr, key=lambda x: x["t1"]) if (x["s"], x["sym"]) == k]
        print("  " + f"{name(*k):12s}" + "".join(f"{c:>6s}" for c in cells)
              + f"{dd_of(allx):7.1f} {('%s %+.1fR' % worst) if worst[0] else '-':>12s} {lm:>8d} of {sum(1 for m in months if any((x['s'], x['sym']) == k and x['m'] == m for x in tr))}")

    print("\n######## Biggest losers: worst single months and longest losing runs per slot")
    cells = []
    for k in slots:
        for m in months:
            xs = [x for x in tr if (x["s"], x["sym"]) == k and x["m"] == m]
            if xs:
                cells.append((sum(x["R"] for x in xs), 100 * sum(x["pnl"] for x in xs) / mstart[m], name(*k), m))
    for r, pct, n, m in sorted(cells)[:12]:
        print(f"  {n:12s} {m}: {r:+.1f}R  ({pct:+.1f}% of the account)")

    print("\n######## What-ifs on the same trades (start $3,000, each trade risks a % of the balance at its entry)")
    base_pct = float(snap.get("risk_per_trade_pct") or 1)
    variants = [
        ("as run: every slot at %g%%" % base_pct, lambda t: base_pct, {}),
        ("every slot at 2%", lambda t: 2.0, {}),
        ("every slot at 1%", lambda t: 1.0, {}),
        ("drop the 5 faded, rest at 2%", lambda t: 0.0 if t["s"] in FADED else 2.0, {}),
        ("faded at 1%, rest at 2%", lambda t: 1.0 if t["s"] in FADED else 2.0, {}),
        ("2%, max 1 gold trade open", lambda t: 2.0, {"max_gold_open": 1}),
        ("2%, max 4 trades open", lambda t: 2.0, {"max_open": 4}),
        ("2%, no new trades after -2R in a day", lambda t: 2.0, {"day_stop_r": 2.0}),
        ("drop faded + max 1 gold + day stop -2R, 2%", lambda t: 0.0 if t["s"] in FADED else 2.0,
         {"max_gold_open": 1, "day_stop_r": 2.0}),
        ("drop faded + max 1 gold + day stop -2R, 3%", lambda t: 0.0 if t["s"] in FADED else 3.0,
         {"max_gold_open": 1, "day_stop_r": 2.0}),
    ]
    half = "2026-07"
    print(f"  {'variant':46s} {'trades':>6s} {'end balance':>13s} {'return':>9s} {'max DD':>7s} {'worst mo':>9s} "
          f"{'losing mo':>9s} {'Jul-Dec ret':>11s}")
    for label, fn, kw in variants:
        fin, mdd, mons, n = simulate(tr, fn, start_bal=start_bal, **kw)
        worst = min(mons.values()) if mons else 0
        lose = sum(1 for v in mons.values() if v < 0)
        h2 = 1.0
        for m, v in mons.items():
            if m >= half:
                h2 *= 1 + v / 100
        print(f"  {label:46s} {n:6d} {fin:13,.0f} {100 * (fin / start_bal - 1):+8.0f}% {mdd:6.1f}% {worst:+8.1f}% "
              f"{lose:>5d}/{len(mons)} {100 * (h2 - 1):+10.0f}%")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("--risk", type=float, default=5.0, help="the run's risk %% when its saved settings lack it")
    a = ap.parse_args()
    import backend  # noqa: F401
    asyncio.run(main_async(a))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
