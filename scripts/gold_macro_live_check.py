"""
scripts/gold_macro_live_check.py - dry run of QL_GoldMacro_v1 on the live data path, places nothing.

    scripts/r.sh demo gold_macro_live_check.py [--day 2026-12-02]

Prints what the strategy reads for the day (latest yield / VIX / EURUSD dates and values, the votes, the side),
the day's window in UTC and Lagos time, the average window range and the pullback level once the window opens,
and replays the day's bars so far through the engine's own on_bar to show whether it would have signalled.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
ET = ZoneInfo("America/New_York")
LAGOS = ZoneInfo("Africa/Lagos")


async def main_async(a) -> int:
    from dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env")
    from backend.core.config_schema import UserConfigV2
    from backend.marketdata import macro_daily as md
    from backend.mt5.data_fetcher import DataFetcher
    from backend.strategies.registry import get_strategy
    cfg = UserConfigV2()
    p = cfg.ql_gold_macro
    eng = get_strategy("QL_GoldMacro_v1")(cfg)
    d = date.fromisoformat(a.day) if a.day else datetime.now(ET).date()
    data = await md.yields_vix(d)
    data["eurusd"] = await md.eurusd(d)
    lag = md.lagged(data, d, p.yields_lag_days)
    for k in ("real10", "nom10", "be10", "vix", "eurusd"):
        s = lag[k][lag[k].index < d]
        tail = ", ".join(f"{i}: {v:.4g}" for i, v in s.tail(3).items())
        print(f"{k:7s} {len(data[k])} days on file; read for {d}: {tail}", flush=True)
    side, votes = await eng.macro_side(d.year * 10000 + d.month * 100 + d.day)
    print(f"\nsignal {p.signal} over {p.lookback_days}d -> side {side} ({'SELL' if side < 0 else 'BUY' if side > 0 else 'no trade'}); "
          f"votes {votes}", flush=True)
    ws = datetime.combine(d, time(p.window_start // 100, p.window_start % 100), tzinfo=ET)
    we = datetime.combine(d, time(p.window_end // 100, p.window_end % 100), tzinfo=ET)
    print(f"window {ws:%H:%M}-{we:%H:%M} New York = {ws.astimezone(timezone.utc):%H:%M}-{we.astimezone(timezone.utc):%H:%M} UTC "
          f"= {ws.astimezone(LAGOS):%H:%M}-{we.astimezone(LAGOS):%H:%M} Lagos", flush=True)

    end = min(datetime.now(timezone.utc), we.astimezone(timezone.utc) + timedelta(minutes=5))
    df = await DataFetcher.get_data_range("XAUUSD", "M5", end - timedelta(days=30), end)
    df = df.reset_index(drop=True)
    print(f"XAUUSD M5 bars: {len(df)}, last {datetime.fromtimestamp(int(df['time'].iloc[-1]), timezone.utc):%Y-%m-%d %H:%M} UTC",
          flush=True)
    t = df["time"].to_numpy("int64")
    hits = []
    for i in range(len(df) - 400, len(df)):
        if i < 300:
            continue
        if t[i] < int(ws.timestamp()) - 600:
            continue
        win = df.iloc[max(0, i - eng.WINDOW + 1): i + 1].reset_index(drop=True)
        s = await eng.on_bar("XAUUSD", "M5", win)
        if s is not None:
            hits.append((datetime.fromtimestamp(int(t[i]), timezone.utc), s))
    from backend.strategies.strategy_roboquant.engine_quant import gold_window_state, _TF_SEC
    o, h, l_ = (df[k].to_numpy(float) for k in ("open", "high", "low"))
    st = None
    for i in range(len(df) - 1, 300, -1):
        if t[i] < int(ws.timestamp()):
            break
        st = gold_window_state(t[: i + 1], o[: i + 1], h[: i + 1], l_[: i + 1], p, _TF_SEC["M5"])
        if st:
            break
    if st:
        lvl = o[st["first"]] - side * p.pullback_atr * st["atrd"]
        print(f"average window range {st['atrd']:.2f}; 08:00 open {o[st['first']]:.2f}; entry level {lvl:.2f}; "
              f"stop {p.stop_atr * st['atrd']:.2f} away", flush=True)
    elif datetime.now(timezone.utc) < ws.astimezone(timezone.utc):
        print("window not open yet", flush=True)
    for when, s in hits:
        print(f"WOULD SIGNAL at bar {when:%H:%M} UTC: {s.direction} entry {s.entry_price:.2f} SL {s.stop_loss:.2f} "
              f"TP {s.take_profit:.2f}", flush=True)
    if not hits:
        print("no signal so far today", flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", default="")
    import backend  # noqa: F401
    import MetaTrader5 as mt5
    mt5.initialize()
    return asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
