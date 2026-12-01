"""
scripts/ct_followups.py - did the copier react when a channel admin managed a running trade?

    cd /opt/algoedge/<inst>/app && PYTHONPATH=. ../venv/bin/python scripts/ct_followups.py [--days 30] [--match NAME] [--all]

For every message the copier saw (copytrade_signals) in the window that is not an OPEN:
  * what the parser made of it then (kind) and what the service did (status, detail),
  * what TODAY's parser makes of it (so a parser fix shows up here before a deploy),
  * whether it was a reply to a signal and whether that signal still had something open.
By default only the interesting ones are listed: follow-ups that did nothing, and chat the
parser ignored that reads like a trade instruction (breakeven, close, SL, secure, partial...).
"""
from __future__ import annotations

import argparse
import asyncio
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

HINT = re.compile(r"BREAK\s*-?\s*EVEN|\bB/?E\b|\bSL\b|STOP\s*LOSS|\bSECURE|\bCLOS|\bEXIT|\bPARTIAL|\bHALF\b|"
                  r"\bRISK[\s-]*FREE|\bZERO RISK|\bENTRY\b|\bCANCEL|\bDELETE|\bREMOVE|\bHOLD|\bTRAIL|\bPROTECT|"
                  r"\bLOCK|\bTAKE (SOME )?PROFIT|\bBOOK|\bMOVE|\bADJUST|\bTP\s*\d", re.I)


def one_line(t: str, n: int) -> str:
    return " ".join((t or "").split())[:n]


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--match", default="")
    ap.add_argument("--all", action="store_true", help="list every non-OPEN message, not just the suspicious ones")
    ap.add_argument("--width", type=int, default=150)
    ap.add_argument("--opens", action="store_true", help="instead: OPENs that were not copied, grouped by reason")
    a = ap.parse_args()

    from sqlalchemy import select
    from backend.copytrade.models import CopyTradeChannel, CopyTradeSignal
    from backend.copytrade.parser import parse_message
    from backend.data.database import async_session

    since = datetime.utcnow() - timedelta(days=a.days)
    async with async_session() as s:
        chans = {c.id: c for c in (await s.execute(select(CopyTradeChannel))).scalars().all()}
        rows = list((await s.execute(select(CopyTradeSignal).where(CopyTradeSignal.created_at >= since)
                                     .order_by(CopyTradeSignal.channel_id, CopyTradeSignal.id))).scalars().all())
    by_msg = {(r.chat_id, r.msg_id): r for r in rows}

    if a.opens:
        why = Counter()
        for r in rows:
            ch = chans.get(r.channel_id)
            name = ((ch.title if ch else "") or str(r.channel_id))[:18]
            if r.kind == "OPEN" and r.status in ("IGNORED", "SKIPPED", "ERROR") and (not a.match or a.match.lower() in name.lower()):
                why[f"{name} {r.status}: {re.sub(r'[0-9.]+', '#', one_line(r.detail, 70))}"] += 1
        for k, v in why.most_common(40):
            print(f"{v:4d} {k}")
        # replies to a message the parser did not take as a signal: was that message a missed signal?
        print("== follow-ups whose parent was not parsed as an OPEN:")
        for r in rows:
            if r.kind in ("BREAKEVEN", "MOVE_SL", "MOVE_TP", "CLOSE", "CANCEL") and r.reply_to:
                par = by_msg.get((r.chat_id, r.reply_to))
                if par is not None and par.kind != "OPEN":
                    print(f"  {one_line(r.text, 40)!r} -> parent {par.kind}: {one_line(par.text, a.width)}")
        return

    per = defaultdict(Counter)
    shown = 0
    for r in rows:
        ch = chans.get(r.channel_id)
        name = (ch.title if ch else str(r.channel_id)) or str(r.channel_id)
        if a.match and a.match.lower() not in name.lower():
            continue
        per[name][f"{r.kind}/{r.status}"] += 1
        if r.kind == "OPEN" or r.edited:
            continue
        now_kind = parse_message(r.text or "").kind
        hint = bool(HINT.search(r.text or ""))
        acted = r.status in ("EXECUTED", "PARTIAL", "DRY_RUN")
        suspicious = (r.kind in ("BREAKEVEN", "MOVE_SL", "MOVE_TP", "CLOSE", "CANCEL") and not acted) or \
                     (r.kind in ("NONE", "INFO") and hint) or (now_kind != r.kind)
        if not (a.all or suspicious):
            continue
        parent = by_msg.get((r.chat_id, r.reply_to)) if r.reply_to else None
        ptxt = f"reply->{parent.kind}#{parent.msg_id}:{parent.status}" if parent else ("reply->?" if r.reply_to else "no-reply")
        when = r.created_at.strftime("%m-%d %H:%M") if r.created_at else "?"
        chg = "" if now_kind == r.kind else f" NOW={now_kind}"
        print(f"[{name[:18]}] {when} #{r.msg_id} {r.kind}/{r.status}{chg} {ptxt} | {one_line(r.detail, 50)}")
        print(f"      {one_line(r.text, a.width)}")
        shown += 1

    print(f"\n== {shown} listed; per channel kind/status counts over {a.days} days:")
    for name, c in sorted(per.items()):
        print(f"  {name[:30]:30s} " + ", ".join(f"{k}={v}" for k, v in c.most_common()))


if __name__ == "__main__":
    asyncio.run(main())
