"""
scripts/ct_set_rules.py - change copy-trading rules for every user on this instance, with a backup.

    cd /opt/algoedge/<inst>/app && PYTHONPATH=. ../venv/bin/python scripts/ct_set_rules.py [--apply]

Without --apply it only prints what would change. The change (29 Nov 2026, Chris):
  account rules : trail_ladder off, be_after_tp 2, split_weights 20/30/50, max_legs 3
  channel rules : drop their own trail_ladder / be_after_tp / split_weights / max_legs so the
                  account rules apply; risk_pct above 5 -> 5
The previous rules are written to data/ct_rules_backup_<time>.json first.
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ACCOUNT = {"trail_ladder": False, "be_after_tp": 2, "split_weights": [20, 30, 50], "max_legs": 3}
DROP_FROM_CHANNEL = ("trail_ladder", "be_after_tp", "split_weights", "max_legs")
MAX_RISK = 5.0


async def main() -> int:
    apply = "--apply" in sys.argv
    from sqlalchemy import select
    from sqlalchemy.orm.attributes import flag_modified

    from backend.copytrade.models import CopyTradeChannel, CopyTradeSettings
    from backend.data.database import async_session

    async with async_session() as s:
        users = (await s.execute(select(CopyTradeSettings))).scalars().all()
        chans = (await s.execute(select(CopyTradeChannel))).scalars().all()
        backup = {"users": {u.user_id: u.rules for u in users},
                  "channels": {str(c.id): {"title": c.title, "rules": c.rules} for c in chans}}
        if apply:
            p = Path("data") / f"ct_rules_backup_{datetime.utcnow():%Y%m%d_%H%M%S}.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(backup, indent=1, default=str))
            print(f"backup: {p.resolve()}")
        for u in users:
            old = dict(u.rules or {})
            new = {**old, **ACCOUNT}
            print(f"account {u.user_id[:8]}: " + ", ".join(f"{k} {old.get(k)!r} -> {new[k]!r}" for k in ACCOUNT)
                  + f" | risk_pct {old.get('risk_pct')!r}")
            if apply:
                u.rules = new
                flag_modified(u, "rules")
        for c in chans:
            old = dict(c.rules or {})
            new = {k: v for k, v in old.items() if k not in DROP_FROM_CHANNEL}
            try:
                if new.get("risk_pct") is not None and float(new["risk_pct"]) > MAX_RISK:
                    new["risk_pct"] = MAX_RISK
            except (TypeError, ValueError):
                pass
            diff = {k: (old.get(k), new.get(k)) for k in set(old) | set(new) if old.get(k) != new.get(k)}
            print(f"  channel {(c.title or str(c.chat_id))[:34]:34s} enabled={c.enabled} "
                  + (", ".join(f"{k} {a!r} -> {b!r}" for k, (a, b) in sorted(diff.items())) or "no change"))
            if apply and diff:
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
