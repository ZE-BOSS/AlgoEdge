"""
scripts/signal_bars_check.py - the bars a live trade was decided on (Trade.chart_data, saved by the bot at signal
time) next to the same bars fetched now from Databento (what a backtest uses) and from this account's Deriv MT5.
Read-only.

    scripts/r.sh live signal_bars_check.py [--since 2026-12-01] [--rows 6]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def frame(cd) -> pd.DataFrame | None:
    try:
        rows = json.loads(cd) if isinstance(cd, str) else cd
    except Exception:  # noqa: BLE001
        return None
    if not rows:
        return None
    df = pd.DataFrame(rows)
    if "time" not in df.columns:
        return None
    t = df["time"]
    if t.dtype.kind in "iuf":
        t = pd.to_numeric(t)
        t = (t // 1000) if t.max() > 1e11 else t
    else:
        t = pd.to_datetime(t, utc=True).astype("int64") // 10 ** 9
    df["time"] = t.astype("int64")
    return df.set_index("time")[["open", "high", "low", "close"]]


async def main_async(a):
    from dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env")
    from sqlalchemy import select

    from backend.data.database import async_session
    from backend.data.models import Trade
    from backend.mt5.data_fetcher import DataFetcher
    since = datetime.fromisoformat(a.since)
    async with async_session() as db:
        trades = list((await db.execute(select(Trade).where(Trade.entry_time >= since).order_by(Trade.entry_time)))
                      .scalars())
    for t in trades:
        if not str(t.strategy_id).startswith(("AV_", "RQ_", "VWAP", "QL_GoldMacro", "VID_")):
            continue
        cd = frame(t.chart_data)
        print(f"\n== {t.entry_time:%m-%d %H:%M} {t.strategy_id} {t.symbol} {t.direction} in {t.entry_price} "
              f"sl {t.stop_loss} -> {t.exit_reason} pnl {t.pnl}")
        if cd is None or not len(cd):
            print("   no bars saved with this trade (a trade copied from the other instance carries none)")
            continue
        step = int(pd.Series(cd.index).diff().median())
        tf = {60: "M1", 300: "M5", 900: "M15", 1800: "M30", 3600: "H1"}.get(step)
        if tf is None:
            print(f"   saved bars step {step}s: unknown timeframe")
            continue
        lo = datetime.fromtimestamp(int(cd.index[-a.rows - 2]), timezone.utc)
        hi = datetime.fromtimestamp(int(cd.index[-1]) + step, timezone.utc)
        os.environ["MARKETDATA_SOURCE"] = "databento"
        try:
            db_ = (await DataFetcher.get_data_range(t.symbol, tf, lo - timedelta(days=1), hi)).set_index("time")
        except Exception as e:  # noqa: BLE001
            db_ = None
            print("   databento fetch failed", e)
        try:
            mt_ = (await DataFetcher.get_data_range(t.symbol, tf, lo - timedelta(days=1), hi, _mt5_only=True)).set_index("time")
        except Exception as e:  # noqa: BLE001
            mt_ = None
            print("   mt5 fetch failed", e)
        print(f"   {tf}; saved frame has {len(cd)} bars, last bar {datetime.fromtimestamp(int(cd.index[-1]), timezone.utc):%H:%M} "
              f"(the bot drops the last row as still forming)")
        print(f"   {'bar':5s} | {'LIVE SAW  o / h / l / c':38s} | {'DATABENTO NOW':38s} | {'DERIV MT5 NOW':38s}")
        for ts in cd.index[-a.rows:]:
            def row(df):
                if df is None or ts not in df.index:
                    return "-".ljust(38)
                r = df.loc[ts]
                return f"{r['open']:.2f} {r['high']:.2f} {r['low']:.2f} {r['close']:.2f}".ljust(38)
            print(f"   {datetime.fromtimestamp(int(ts), timezone.utc):%H:%M} | {row(cd)} | {row(db_)} | {row(mt_)}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-12-01")
    ap.add_argument("--rows", type=int, default=6)
    a = ap.parse_args()
    import backend  # noqa: F401
    import MetaTrader5 as mt5
    mt5.initialize()
    asyncio.run(main_async(a))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
