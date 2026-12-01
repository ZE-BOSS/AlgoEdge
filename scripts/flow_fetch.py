"""
scripts/flow_fetch.py - download Databento trades (aggressor side) for chosen windows and keep them as
minute order-flow bars, for the order-flow / absorption studies. Run on the instance that holds the key:

    scripts/r.sh live flow_fetch.py [--what releases,sessions]

Per minute (true UTC): open high low close volume buy sell big_buy big_sell, plus where the volume traded
inside the minute: vol_hi / buy_hi / sell_hi = contracts traded within 1 tick of the minute's high (and
who hit them), vol_lo / buy_lo / sell_lo the same at the low - the raw material for absorption (heavy
aggression at an extreme that does not move price).

Writes data/flow_windows/<future>/<YYYY-mm-ddTHHMM>.parquet in this checkout; a window already on disk is
skipped, so it can be re-run after an interruption.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
ET = ZoneInfo("America/New_York")
OUT = ROOT / "data" / "flow_windows"
FUT = {"GC.v.0": (0.1, 20), "NQ.v.0": (0.25, 15), "YM.v.0": (1.0, 10)}


def minutes(tr: pd.DataFrame, tick: float, big: int) -> pd.DataFrame:
    t = tr.reset_index() if "ts_event" not in tr.columns else tr
    df = pd.DataFrame({
        "minute": pd.to_datetime(t["ts_event"], utc=True).dt.floor("1min"),
        "px": t["price"].astype(float).to_numpy(), "size": t["size"].astype(float).to_numpy(),
        "side": t["side"].astype(str).to_numpy()})
    df["buy"] = np.where(df["side"] == "B", df["size"], 0.0)
    df["sell"] = np.where(df["side"] == "A", df["size"], 0.0)
    df["big_buy"] = np.where(df["size"] >= big, df["buy"], 0.0)
    df["big_sell"] = np.where(df["size"] >= big, df["sell"], 0.0)
    g = df.groupby("minute")
    hi = g["px"].transform("max")
    lo = g["px"].transform("min")
    at_hi = df["px"] >= hi - tick * 1.01
    at_lo = df["px"] <= lo + tick * 1.01
    for nm, m in (("hi", at_hi), ("lo", at_lo)):
        df[f"vol_{nm}"] = np.where(m, df["size"], 0.0)
        df[f"buy_{nm}"] = np.where(m, df["buy"], 0.0)
        df[f"sell_{nm}"] = np.where(m, df["sell"], 0.0)
    g = df.groupby("minute")
    out = pd.DataFrame({"open": g["px"].first(), "high": g["px"].max(), "low": g["px"].min(),
                        "close": g["px"].last(), "volume": g["size"].sum()})
    for c in ("buy", "sell", "big_buy", "big_sell", "vol_hi", "buy_hi", "sell_hi", "vol_lo", "buy_lo", "sell_lo"):
        out[c] = g[c].sum()
    out.index = out.index.tz_convert(None)
    out.index.name = "time"
    return out


def windows(what: set[str]) -> list[tuple[datetime, datetime]]:
    from backend.strategies.macro.calendar import events
    w = []
    if "releases" in what:
        for e in events(datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2026, 12, 1, tzinfo=timezone.utc)):
            w.append((e["time"] - timedelta(minutes=60), e["time"] + timedelta(minutes=120)))
    if "sessions" in what:
        d = date(2026, 1, 2)
        while d < date(2026, 12, 1):
            if d.weekday() < 5:
                w.append((datetime.combine(d, time(9, 0), tzinfo=ET).astimezone(timezone.utc),
                          datetime.combine(d, time(11, 30), tzinfo=ET).astimezone(timezone.utc)))
            d += timedelta(days=1)
    return w


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--what", default="releases,sessions")
    a = ap.parse_args()
    from dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env")
    import databento as db
    from backend.marketdata import history
    c = history.client()
    ws = windows({x.strip() for x in a.what.split(",")})
    print(f"{len(ws)} windows x {len(FUT)} futures", flush=True)
    done = skipped = failed = 0
    for k, (s, e) in enumerate(ws):
        for fut, (tick, big) in FUT.items():
            f = OUT / fut / f"{s.strftime('%Y-%m-%dT%H%M')}.parquet"
            if f.exists():
                skipped += 1
                continue
            f.parent.mkdir(parents=True, exist_ok=True)
            try:
                with tempfile.TemporaryDirectory() as td:
                    p = os.path.join(td, "w.dbn.zst")
                    history._retry(c.timeseries.get_range, dataset=history.DATASET, schema="trades", symbols=[fut],
                                   stype_in="continuous", start=s.isoformat(), end=e.isoformat(), path=p)
                    tr = db.DBNStore.from_file(p).to_df()
                m = minutes(tr, tick, big) if tr is not None and len(tr) else pd.DataFrame()
                m.to_parquet(f)
                done += 1
            except Exception as ex:  # noqa: BLE001
                failed += 1
                print(f"  {fut} {s:%Y-%m-%d %H:%M}: {type(ex).__name__}: {str(ex)[:150]}", flush=True)
        if k % 20 == 0:
            print(f"{k + 1}/{len(ws)} windows - fetched {done}, had {skipped}, failed {failed}", flush=True)
    print(f"DONE fetched {done}, had {skipped}, failed {failed}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
