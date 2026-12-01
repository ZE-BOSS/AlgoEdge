"""
scripts/ct_apply_groups.py - write ct_group_grid.py's per-group recommendation into this instance.

    cd /opt/algoedge/<inst>/app && PYTHONPATH=. ../venv/bin/python scripts/ct_apply_groups.py rec.json [--apply]

KEEP groups: their own copy rules get the recommended exits, legs, split, stop fraction and risk %
(other channel rules - symbol maps, filters - are kept). DROP groups: switched off (not deleted; switch
them back on in the app). Prints the change first; --apply writes it, after a backup of every channel's
rules and switch to data/ct_groups_backup_<time>.json.
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
KEYS = ("be_after_tp", "trail_ladder", "max_legs", "sl_fraction", "split_weights", "risk_pct")


async def main() -> int:
    rec = json.loads(Path(sys.argv[1]).read_text())
    apply = "--apply" in sys.argv
    from sqlalchemy import select
    from sqlalchemy.orm.attributes import flag_modified

    from backend.copytrade.models import CopyTradeChannel
    from backend.data.database import async_session

    async with async_session() as s:
        chans = {str(c.id): c for c in (await s.execute(select(CopyTradeChannel))).scalars().all()}
        if apply:
            p = Path("data") / f"ct_groups_backup_{datetime.utcnow():%Y%m%d_%H%M%S}.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({k: {"title": c.title, "enabled": c.enabled, "rules": c.rules}
                                     for k, c in chans.items()}, indent=1, default=str))
            print(f"backup: {p.resolve()}")
        for cid, r in rec.items():
            c = chans.get(cid)
            if c is None:
                print(f"  {r['title']}: not on this instance")
                continue
            if r["verdict"] == "DROP":
                print(f"  DROP {c.title[:34]:34s} enabled {c.enabled} -> False   ({'; '.join(r['reasons'])})")
                if apply:
                    c.enabled = False
                continue
            old = dict(c.rules or {})
            new = {**old, **{k: r["rules"][k] for k in KEYS}}
            diff = ", ".join(f"{k} {old.get(k)!r} -> {new[k]!r}" for k in KEYS if old.get(k) != new[k])
            print(f"  KEEP {c.title[:34]:34s} {diff or 'no change'}")
            if apply:
                c.rules = new
                flag_modified(c, "rules")
        if apply:
            await s.commit()
            print("applied")
        else:
            print("dry run - add --apply to write")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
