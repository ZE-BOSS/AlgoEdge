"""
scripts/ct_channels.py - the copy-trading channels on this instance and what they post. Read-only.

    cd /opt/algoedge/<inst>/app && PYTHONPATH=. ../venv/bin/python scripts/ct_channels.py [--samples N] [--match text]

Per channel: id, title, enabled, when added, messages stored, first/last message, how many parsed as
OPEN signals / follow-ups / other; then N recent raw messages of each (or of the channels whose title
contains --match), to see how they write.
"""
from __future__ import annotations

import argparse
import asyncio
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--samples", type=int, default=0)
    ap.add_argument("--match", default="")
    a = ap.parse_args()
    from sqlalchemy import desc, func, select

    from backend.copytrade.models import CopyTradeChannel, CopyTradeSignal
    from backend.data.database import async_session

    async with async_session() as s:
        chans = (await s.execute(select(CopyTradeChannel).order_by(CopyTradeChannel.created_at))).scalars().all()
        for c in chans:
            kinds = dict((await s.execute(select(CopyTradeSignal.kind, func.count()).where(
                CopyTradeSignal.channel_id == c.id).group_by(CopyTradeSignal.kind))).all())
            rng = (await s.execute(select(func.min(CopyTradeSignal.created_at), func.max(CopyTradeSignal.created_at)).where(
                CopyTradeSignal.channel_id == c.id))).one()
            print(f"{c.id} '{c.title}' @{c.username or '-'} chat {c.chat_id} enabled={c.enabled} added {c.created_at:%Y-%m-%d} msgs {sum(kinds.values())} "
                  f"{dict(kinds)} first {rng[0]:%m-%d} last {rng[1]:%m-%d}" if rng[0] else
                  f"{c.id} '{c.title}' @{c.username or '-'} chat {c.chat_id} enabled={c.enabled} added {c.created_at:%Y-%m-%d} no messages stored")
        if a.samples:
            for c in chans:
                if a.match and a.match.lower() not in (c.title or "").lower():
                    continue
                rows = (await s.execute(select(CopyTradeSignal).where(CopyTradeSignal.channel_id == c.id)
                                        .order_by(desc(CopyTradeSignal.created_at)).limit(a.samples))).scalars().all()
                print(f"\n######## {c.title}")
                for r in reversed(rows):
                    t = re.sub(r"\s+", " ", r.text or "").strip()
                    print(f"  [{r.created_at:%m-%d %H:%M} {r.kind}] {t[:400]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
