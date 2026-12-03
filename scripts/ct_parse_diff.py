"""
scripts/ct_parse_diff.py - this checkout's parser against the instance's deployed one, on every message
of every copy-trading channel (copier DB + the backtester's Telegram cache). Read-only.

    scripts/r.sh demo ct_parse_diff.py [--n 6] [--match TITLE]

Per channel: messages, how many parse differently, the kind changes (old -> new) with counts, and up to
--n examples of each change. OPENs whose numbers changed are shown too.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def load_old():
    path = Path.cwd() / "backend" / "copytrade" / "parser.py"       # r.sh runs in the instance's app dir
    spec = importlib.util.spec_from_file_location("deployed_parser", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["deployed_parser"] = mod
    spec.loader.exec_module(mod)
    return mod.parse_message, path


def key(p) -> tuple:
    if p.kind == "OPEN":
        return (p.kind, p.symbol, p.side, p.entry, p.sl, tuple(p.tps), p.complete)
    return (p.kind, p.close_fraction, p.also_breakeven, p.new_price)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=6)
    ap.add_argument("--match", default="")
    ap.add_argument("--w", type=int, default=120)
    a = ap.parse_args()
    import backend  # noqa: F401
    from sqlalchemy import select

    from backend.copytrade import backtest as bt
    from backend.copytrade.models import CopyTradeChannel, CopyTradeSignal
    from backend.copytrade.parser import parse_message as new
    from backend.data.database import async_session

    old, path = load_old()
    print(f"old = {path}\nnew = {ROOT / 'backend/copytrade/parser.py'}")
    async with async_session() as s:
        chans = [c for c in (await s.execute(select(CopyTradeChannel))).scalars()
                 if a.match.lower() in (c.title or "").lower()]
        tot = Counter()
        for ch in chans:
            rows = (await s.execute(select(CopyTradeSignal).where(CopyTradeSignal.channel_id == ch.id))).scalars().all()
            msgs = {int(r.msg_id): r.text or "" for r in rows}
            p = bt._cache_path(ch.chat_id)
            if p.exists():
                for m in json.loads(p.read_text()).get("messages") or []:
                    msgs.setdefault(int(m["id"]), m.get("text") or "")
            changes, ex = Counter(), defaultdict(list)
            for mid, t in sorted(msgs.items()):
                if not t.strip():
                    continue
                po, pn = old(t), new(t)
                if key(po) != key(pn):
                    k = f"{po.kind}->{pn.kind}" if po.kind != pn.kind else f"{po.kind} numbers"
                    changes[k] += 1
                    if len(ex[k]) < a.n:
                        ex[k].append((mid, po, pn, t))
            tot["msgs"] += len(msgs)
            tot["changed"] += sum(changes.values())
            print(f"\n## {ch.title[:40]} | {len(msgs)} msgs | changed {sum(changes.values())}: "
                  + ", ".join(f"{k} {v}" for k, v in changes.most_common()))
            for k, lst in ex.items():
                for mid, po, pn, t in lst:
                    f = lambda q: (f"{q.symbol} {q.side} e{q.entry} sl{q.sl} tp{list(q.tps)}" if q.kind == "OPEN"
                                   else f"{q.kind} {q.close_fraction or ''}{' +BE' if q.also_breakeven else ''}")
                    print(f"  [{k}] #{mid} {f(po)} => {f(pn)} | "
                          + " / ".join(x.strip() for x in t.split(chr(10)) if x.strip())[:a.w])
        print(f"\nTOTAL {tot['msgs']} messages, {tot['changed']} parse differently")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
