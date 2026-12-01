"""
scripts/flow_cost.py - what Databento would charge for the trades (order flow) needed to retest the
release and the daily-bias strategies with delta and absorption. Asks the price only; downloads nothing.

    scripts/r.sh demo flow_cost.py
"""
from __future__ import annotations

import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
ET = ZoneInfo("America/New_York")
FUT = ["GC.v.0", "NQ.v.0", "YM.v.0"]


def main() -> int:
    from dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env")   # r.sh runs in the instance's app dir; this checkout has no .env
    from backend.marketdata import history
    from backend.strategies.macro.calendar import events
    c = history.client()
    ev = events(datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2026, 12, 1, tzinfo=timezone.utc))

    def cost(windows):
        tot = 0.0
        size = 0
        for s, e in windows:
            kw = dict(dataset=history.DATASET, schema="trades", symbols=FUT, stype_in="continuous",
                      start=s.isoformat(), end=e.isoformat())
            tot += float(c.metadata.get_cost(**kw))
            try:
                size += int(c.metadata.get_billable_size(**kw))
            except Exception:
                pass
        return tot, size

    rel = [(x["time"] - timedelta(minutes=60), x["time"] + timedelta(minutes=120)) for x in ev]
    a, sa = cost(rel)
    print(f"release windows (-60..+120 min) x {len(rel)} releases x GC/NQ/YM: ${a:.2f}, {sa / 1e9:.2f} GB", flush=True)
    d = date(2026, 1, 2)
    ses = []
    while d < date(2026, 12, 1):
        if d.weekday() < 5:
            ses.append((datetime.combine(d, time(9, 30), tzinfo=ET).astimezone(timezone.utc),
                        datetime.combine(d, time(11, 30), tzinfo=ET).astimezone(timezone.utc)))
        d += timedelta(days=1)
    b, sb = cost(ses[::10])
    print(f"NY 09:30-11:30 x {len(ses)} days x GC/NQ/YM: ~${b * 10:.2f}, ~{sb * 10 / 1e9:.2f} GB "
          f"(estimated from every 10th day)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
