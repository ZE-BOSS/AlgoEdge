"""
scripts/ct_msgs.py - a channel's messages in a time window, as the copier stored and handled them, with its orders.

    scripts/r.sh live ct_msgs.py "Inner Circle" 2026-11-27T05:00 2026-11-27T08:00
Read-only. Times UTC.
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def main() -> None:
    from dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env")
    from sqlalchemy import select

    from backend.copytrade.models import CopyTradeChannel, CopyTradeOrder, CopyTradeSignal
    from backend.data.database import async_session
    part, a, b = sys.argv[1].lower(), datetime.fromisoformat(sys.argv[2]), datetime.fromisoformat(sys.argv[3])
    async with async_session() as s:
        ch = next(c for c in (await s.execute(select(CopyTradeChannel))).scalars() if part in (c.title or "").lower())
        rows = (await s.execute(select(CopyTradeSignal).where(CopyTradeSignal.channel_id == ch.id,
                CopyTradeSignal.created_at >= a, CopyTradeSignal.created_at < b).order_by(CopyTradeSignal.id))).scalars().all()
        print(f"{ch.title}: {len(rows)} rows")
        for r in rows:
            print(f"{r.created_at:%m-%d %H:%M:%S} msg {r.msg_id} re {r.reply_to} {r.kind:9s} {r.status:9s} "
                  f"| {' / '.join((r.text or '').split(chr(10)))[:90]} | {(r.detail or '')[:110]} | {r.actions}"[:420])
            for o in (await s.execute(select(CopyTradeOrder).where(CopyTradeOrder.signal_id == r.id))).scalars():
                print(f"      leg {o.leg} {o.kind} {o.side} {o.volume} @ {o.entry} sl {o.sl} tp {o.tp} {o.status} "
                      f"upd {o.updated_at:%m-%d %H:%M:%S} | {(o.detail or '')[:120]}")


if __name__ == "__main__":
    import backend  # noqa: F401
    asyncio.run(main())
