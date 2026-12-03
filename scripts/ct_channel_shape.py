"""
scripts/ct_channel_shape.py - what each channel's signals look like: how many targets they carry, how often a
zone, open TP or stop is given, and how many legs this instance actually opened per signal. Read-only.

    scripts/r.sh live ct_channel_shape.py [--days 60]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def main(days: int) -> None:
    from dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env")
    from sqlalchemy import select

    from backend.copytrade.models import CopyTradeChannel, CopyTradeOrder, CopyTradeSignal
    from backend.data.database import async_session
    since = datetime.utcnow() - timedelta(days=days)
    async with async_session() as s:
        chans = {c.id: c for c in (await s.execute(select(CopyTradeChannel))).scalars()}
        sigs = list((await s.execute(select(CopyTradeSignal).where(CopyTradeSignal.kind == "OPEN",
                                                                   CopyTradeSignal.created_at >= since))).scalars())
        orders = defaultdict(set)
        filled = defaultdict(set)
        for o in (await s.execute(select(CopyTradeOrder).where(CopyTradeOrder.created_at >= since))).scalars():
            orders[o.signal_id].add(o.leg)
            if o.ticket and str(o.status) in ("OPEN", "CLOSED"):
                filled[o.signal_id].add(o.leg)
    by = defaultdict(list)
    for x in sigs:
        by[x.channel_id].append(x)
    for cid, xs in sorted(by.items(), key=lambda kv: -len(kv[1])):
        c = chans.get(cid)
        st = Counter(x.status for x in xs)
        ntp = Counter(len((x.parsed or {}).get("tps") or []) for x in xs)
        openx = sum(1 for x in xs if (x.parsed or {}).get("tp_open"))
        zone = sum(1 for x in xs if (x.parsed or {}).get("entry_low") not in (None, (x.parsed or {}).get("entry_high")))
        legs = Counter(len(orders[x.id]) for x in xs if orders[x.id])
        fl = Counter(len(filled[x.id]) for x in xs if orders[x.id])
        print(f"{(c.title if c else str(cid))[:34]:34s} {len(xs):3d} signals | targets per signal "
              + " ".join(f"{k}TP:{v}" for k, v in sorted(ntp.items()))
              + f" | open TP {openx} | zone {zone} | legs placed " + " ".join(f"{k}:{v}" for k, v in sorted(legs.items()))
              + " | legs filled " + " ".join(f"{k}:{v}" for k, v in sorted(fl.items()))
              + f" | status {dict(st)}"
              + f" | rules {json.dumps({k: (c.rules or {}).get(k) for k in ('max_legs', 'be_after_tp')}) if c else ''}")
        for x in xs[-2:]:
            print("     e.g. " + " / ".join((x.text or "").split("\n"))[:150])
    for p in sorted(Path("data").glob("ct_*rec*.json")) + sorted(Path("data").glob("ct_group*.json")):
        print("file:", p)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=60)
    a = ap.parse_args()
    import backend  # noqa: F401
    asyncio.run(main(a.days))
