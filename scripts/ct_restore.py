"""scripts/ct_restore.py <backup.json> --only NAME [--apply] - put one channel's rules and switch back
from a ct_apply_groups / ct_set_rules backup (data/ct_groups_backup_<time>.json)."""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def main() -> int:
    bk = json.loads(Path(sys.argv[1]).read_text())
    only = sys.argv[sys.argv.index("--only") + 1].lower()
    apply = "--apply" in sys.argv
    from sqlalchemy.orm.attributes import flag_modified
    from backend.copytrade.models import CopyTradeChannel
    from backend.data.database import async_session
    async with async_session() as s:
        for cid, old in bk.items():
            if only not in (old.get("title") or "").lower():
                continue
            c = await s.get(CopyTradeChannel, int(cid))
            if c is None:
                continue
            print(f"{c.title}: rules {c.rules} -> {old['rules']}; enabled {c.enabled} -> {old['enabled']}")
            if apply:
                c.rules, c.enabled = old["rules"], old["enabled"]
                flag_modified(c, "rules")
        if apply:
            await s.commit()
            print("restored")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
