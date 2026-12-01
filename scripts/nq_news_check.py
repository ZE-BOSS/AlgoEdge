"""
scripts/nq_news_check.py [--symbols XAUUSD,"US Tech 100"] [--start 2026-01-01] [--end 2026-11-30]

RQ_NQPrecision_v1 enters at the 10:00 ET open - the minute the US 10:00 data come out (ISM manufacturing
on the 1st business day, ISM services on the 3rd, JOLTS, consumer confidence, new home sales...). On
1 Dec 2026 it bought gold 5 s after ISM manufacturing beat and was stopped out 40 s later.
This runs the app backtest (its own 0.136R target) and splits the trades:
  * ISM days (1st and 3rd US business day of the month) vs the rest,
  * "shock" days - the 10:00 ET minute's range over 3x the average 1-minute range of the hour before -
    vs the rest,
so a news filter can be judged on numbers.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

ET = ZoneInfo("America/New_York")
US_HOLIDAYS_2026 = {"2026-01-01", "2026-01-19", "2026-02-16", "2026-05-25", "2026-06-19", "2026-07-03",
                    "2026-09-07", "2026-10-12", "2026-11-11", "2026-11-26", "2026-12-25"}


def business_days(year, month):
    d = datetime(year, month, 1)
    out = []
    while d.month == month:
        if d.weekday() < 5 and d.strftime("%Y-%m-%d") not in US_HOLIDAYS_2026:
            out.append(d.date())
        d += timedelta(days=1)
    return out


def ism_days(start, end):
    days = {}
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        b = business_days(y, m)
        if len(b) >= 3:
            days[b[0]] = "ISM manufacturing"
            days[b[2]] = "ISM services"
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return days


def stats(rows):
    if not rows:
        return "   0"
    r = [x["r"] for x in rows]
    w = [x for x in r if x > 0]
    lo = [x for x in r if x < 0]
    pf = sum(w) / -sum(lo) if lo else 99.0
    return f"{len(r):4d} trades  win {len(w) / len(r):4.0%}  PF {pf:5.2f}  avg {np.mean(r):+.3f}R  total {sum(r):+6.2f}R"


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="XAUUSD,US Tech 100")
    ap.add_argument("--start", default="2026-01-01")
    ap.add_argument("--end", default="2026-11-30")
    ap.add_argument("--risk", type=float, default=5.0)
    a = ap.parse_args()
    import backend  # noqa: F401  (installs the MT5 bridge)
    import run_app_backtest as RA
    import MetaTrader5 as mt5
    from backend.strategies.strategy_defaults import STRATEGY_DEFAULTS

    d0 = datetime.fromisoformat(a.start)
    d1 = datetime.fromisoformat(a.end)
    isms = ism_days(d0, d1)
    tp = float(STRATEGY_DEFAULTS["RQ_NQPrecision_v1"]["tp1_rr"])
    for sym in [s.strip() for s in a.symbols.split(",") if s.strip()]:
        dump = Path(tempfile.gettempdir()) / f"nqnews_{abs(hash(sym))}.json"
        dump.unlink(missing_ok=True)
        ns = argparse.Namespace(strategy="RQ_NQPrecision_v1", symbol=sym, start=a.start, end=a.end, balance=10000.0,
                                risk=a.risk, tp1_rr=tp, min_rr=tp, daily_dd=50.0, weekly_dd=90.0, max_positions=5,
                                max_per_symbol=1, max_daily_trades=50, sizing_basis="BALANCE", pyramiding=False,
                                fill_model="CONSERVATIVE", strategy_params="{}", dump=str(dump), spread_pips=None,
                                commission=None, slippage=None, max_margin_pct=None, terminal=None)
        await RA.run(ns)
        trades = json.loads(dump.read_text()) if dump.exists() else []
        mt5.initialize()
        parts = []
        t = d0
        while t < d1 + timedelta(days=1):
            r = mt5.copy_rates_range(sym, mt5.TIMEFRAME_M1, t, min(t + timedelta(days=20), d1 + timedelta(days=1)))
            if r is not None and len(r):
                parts.append(r)
            t += timedelta(days=20)
        bars = np.concatenate(parts) if parts else None
        rng = {}
        if bars is not None:
            df = pd.DataFrame({"t": bars["time"], "r": bars["high"] - bars["low"]}).drop_duplicates("t").set_index("t")
            ser = df["r"]
        rows = []
        for tr in trades:
            et = datetime.fromtimestamp(float(tr["entry_time"]), timezone.utc).astimezone(ET)
            bb = float(tr.get("balance_before") or 0)
            if bb <= 0:
                continue
            r = float(tr["pnl"]) / (bb * a.risk / 100)
            ten = et.replace(hour=10, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
            k = int(ten.timestamp())
            shock = None
            if bars is not None and k in ser.index:
                prev = ser.loc[k - 3600:k - 60]
                shock = float(ser.loc[k]) / float(prev.mean()) if len(prev) and prev.mean() > 0 else None
            rows.append({"day": et.date(), "r": r, "ism": isms.get(et.date()), "shock": shock,
                         "exit": tr.get("exit_reason")})
        print(f"\n######## {sym}: RQ_NQPrecision_v1 {a.start}..{a.end}, target {tp}R, R net of costs")
        print("all          ", stats(rows))
        print("ISM days     ", stats([x for x in rows if x["ism"]]))
        print("other days   ", stats([x for x in rows if not x["ism"]]))
        sh = [x for x in rows if x["shock"] is not None]
        print("10:00 shock  ", stats([x for x in sh if x["shock"] > 3]), "(10:00 minute range > 3x the hour's average)")
        print("no shock     ", stats([x for x in sh if x["shock"] <= 3]))
        print("losses:")
        for x in rows:
            if x["r"] < 0:
                print(f"   {x['day']} {x['r']:+.2f}R  {x['ism'] or '':18s} 10:00 range x{(x['shock'] or 0):.1f}  {x['exit']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
