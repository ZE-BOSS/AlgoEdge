"""
scripts/ct_rules_show.py - the copy-trading rules this instance actually runs with, per channel: the global rules,
each channel's own overrides, and the merged values of the exit/size keys. Read-only.

    scripts/r.sh live ct_rules_show.py
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
KEYS = ("risk_pct", "max_legs", "split_weights", "be_after_tp", "trail_ladder", "sl_fraction", "follow_breakeven",
        "be_min_profit_usd", "stack_at_tp1")


async def main() -> None:
    from dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env")
    from sqlalchemy import select

    from backend.copytrade.models import CopyTradeChannel, CopyTradeSettings
    from backend.copytrade.rules import merge_rules
    from backend.data.database import async_session
    async with async_session() as s:
        for st in (await s.execute(select(CopyTradeSettings))).scalars():
            print(f"user {st.user_id} enabled={st.enabled} dry_run={st.dry_run}")
            print("  GLOBAL: " + ", ".join(f"{k}={(st.rules or {}).get(k)!r}" for k in KEYS))
            chans = (await s.execute(select(CopyTradeChannel).where(CopyTradeChannel.user_id == st.user_id))).scalars()
            for c in sorted(chans, key=lambda c: (not c.enabled, c.title or "")):
                own = {k: v for k, v in (c.rules or {}).items() if k in KEYS}
                m = merge_rules(st.rules, c.rules)
                print(f"  {'ON ' if c.enabled else 'off'} {c.id} {str(c.title)[:30]:30s} own={json.dumps(own)}")
                print(f"      runs with: " + ", ".join(f"{k}={m.get(k)!r}" for k in KEYS[:6]))
    for p in sorted(Path("data").glob("ct_groups_backup_*.json")):
        print("backup file:", p, p.stat().st_size)


if __name__ == "__main__":
    import backend  # noqa: F401
    asyncio.run(main())
