"""scripts/ct_set_channel.py --only NAME --set key=json [--set ...] [--apply] - set copy rules on matching
channels of this instance, after a backup of every channel to data/ct_groups_backup_<time>.json."""
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def main() -> int:
    a = sys.argv
    only = [a[i + 1].lower() for i, x in enumerate(a) if x == "--only"]
    sets = dict(a[i + 1].split("=", 1) for i, x in enumerate(a) if x == "--set")
    sets = {k: json.loads(v) for k, v in sets.items()}
    apply = "--apply" in a
    from sqlalchemy import select
    from sqlalchemy.orm.attributes import flag_modified
    from backend.copytrade.models import CopyTradeChannel
    from backend.data.database import async_session
    async with async_session() as s:
        chans = (await s.execute(select(CopyTradeChannel))).scalars().all()
        if apply:
            p = Path("data") / f"ct_groups_backup_{datetime.utcnow():%Y%m%d_%H%M%S}.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({str(c.id): {"title": c.title, "enabled": c.enabled, "rules": c.rules} for c in chans},
                                    indent=1, default=str))
            print(f"backup: {p.resolve()}")
        for c in chans:
            if not any(o in (c.title or "").lower() for o in only):
                continue
            old = dict(c.rules or {})
            new = {**old, **sets}
            print(f"{c.title[:34]:34s} " + ", ".join(f"{k} {old.get(k)!r} -> {v!r}" for k, v in sets.items()))
            if apply:
                c.rules = new
                flag_modified(c, "rules")
        if apply:
            await s.commit()
            print("applied")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
