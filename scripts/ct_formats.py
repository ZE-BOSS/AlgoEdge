"""
scripts/ct_formats.py - how a copy-trading channel writes, and what our parser makes of it. Read-only.

    scripts/r.sh demo ct_formats.py --match "JAMES"                    # kinds + the commonest message shapes
    scripts/r.sh demo ct_formats.py --match "JAMES" --kind OPEN --n 20  # 20 messages the parser read as OPEN
    scripts/r.sh demo ct_formats.py --match "JAMES" --kind MISSED       # look like a trade, not parsed as one
    scripts/r.sh demo ct_formats.py --match "JAMES" --kind NONE --skip 40 --n 20

Messages = the copier's DB rows plus the app backtester's Telegram download (data/copytrade_bt_cache).
Each printed message is one line: time, id, reply-to, parsed kind and fields, then the text with
newlines shown as " / ".
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TRADE_RX = re.compile(r"\b(BUY|SELL|LONG|SHORT)\b", re.I)
NUM_RX = re.compile(r"\d{2,}(?:[.,]\d+)?")


def shape(text: str) -> str:
    import unicodedata
    text = unicodedata.normalize("NFKC", text)
    t = re.sub(r"\d+(?:[.,]\d+)?", "#", text.upper())
    t = re.sub(r"[^\w#@:/\-+. ]+", " ", t)
    return " / ".join(" ".join(l.split()) for l in t.split("\n") if l.strip())[:110]


def brief(pm) -> str:
    if pm.kind == "OPEN":
        return (f"{pm.symbol} {pm.side} {pm.order_type} e{pm.entry}"
                + (f"[{pm.entry_low}-{pm.entry_high}]" if pm.entry_low else "")
                + f" sl{pm.sl} tp{','.join(f'{t:g}' for t in pm.tps)}")
    extra = {k: v for k, v in (("sl", pm.sl), ("tps", pm.tps)) if v}
    return pm.kind + (f" {extra}" if extra else "")


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--match", required=True)
    ap.add_argument("--kind", default="")
    ap.add_argument("--n", type=int, default=15)
    ap.add_argument("--skip", type=int, default=0)
    ap.add_argument("--w", type=int, default=230)
    ap.add_argument("--shapes", type=int, default=25)
    ap.add_argument("--grep", default="", help="only messages matching this regex (case-insensitive, on NFKC text)")
    a = ap.parse_args()
    import backend  # noqa: F401
    from sqlalchemy import select

    from backend.copytrade import backtest as bt
    from backend.copytrade.models import CopyTradeChannel, CopyTradeSignal
    from backend.copytrade.parser import parse_message
    from backend.data.database import async_session

    async with async_session() as s:
        chans = [c for c in (await s.execute(select(CopyTradeChannel))).scalars()
                 if a.match.lower() in (c.title or "").lower()]
        if len(chans) != 1:
            print(f"{len(chans)} channels match {a.match!r}: {[c.title for c in chans]}")
            return 1
        ch = chans[0]
        rows = (await s.execute(select(CopyTradeSignal).where(CopyTradeSignal.channel_id == ch.id))).scalars().all()
    msgs = {int(r.msg_id): {"id": int(r.msg_id), "date": r.created_at.isoformat(), "text": r.text or "",
                            "reply_to": r.reply_to} for r in rows}
    p = bt._cache_path(ch.chat_id)
    fetched = "-"
    if p.exists():
        cm = json.loads(p.read_text())
        fetched = cm.get("fetched_at") or cm.get("ts") or "?"
        for m in cm.get("messages") or []:
            msgs.setdefault(int(m["id"]), m)
    allm = sorted(msgs.values(), key=lambda m: m["id"])
    print(f"{ch.title} chat {ch.chat_id} enabled={ch.enabled} rules={json.dumps(ch.rules or {})}")
    print(f"{len(allm)} messages ({len(rows)} in DB, cache fetched {fetched}) "
          f"{allm[0]['date'][:10] if allm else ''} .. {allm[-1]['date'][:10] if allm else ''}")
    out, kinds = [], Counter()
    for m in allm:
        t = (m.get("text") or "").strip()
        if not t:
            kinds["(media)"] += 1
            continue
        pm = parse_message(t)
        k = pm.kind
        if k != "OPEN" and TRADE_RX.search(t) and len(NUM_RX.findall(t)) >= 2:
            k2 = "MISSED"
        elif k == "OPEN" and (pm.sl is None or not pm.side):
            k2 = "OPEN_INCOMPLETE"
        else:
            k2 = k
        kinds[k2] += 1
        out.append((k2, m, pm, t))
    print("kinds: " + ", ".join(f"{k} {v}" for k, v in kinds.most_common()))
    if not a.kind:
        sh = Counter(shape(t) for _, _, _, t in out)
        print(f"\ncommonest shapes (digits as #), of {len(sh)}:")
        for s_, n in sh.most_common(a.shapes):
            print(f"{n:4d}  {s_}")
        return 0
    import unicodedata
    gx = re.compile(a.grep, re.I) if a.grep else None
    sel = [x for x in out if (x[0] == a.kind.upper() or a.kind.upper() == "ALL")
           and (gx is None or gx.search(unicodedata.normalize("NFKC", x[3])))]
    print(f"\n{len(sel)} {a.kind.upper()}; showing {a.skip}..{a.skip + a.n}")
    for k2, m, pm, t in sel[a.skip:a.skip + a.n]:
        print(f"{m['date'][5:16]} #{m['id']} re{m.get('reply_to') or '-'} [{brief(pm)}] | "
              + " / ".join(l.strip() for l in t.split("\n") if l.strip())[:a.w])
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
