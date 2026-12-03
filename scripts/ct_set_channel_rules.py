"""
scripts/ct_set_channel_rules.py - set copy-trading rules on named channels of this instance (other rules kept).

    scripts/r.sh live ct_set_channel_rules.py '<json {"title part": {"key": value, ...}}>' [--apply]

Prints each change first; --apply writes it, after a backup of every channel's rules to
data/ct_rules_backup_<time>.json. Only keys the copier knows (copytrade.rules.DEFAULT_RULES) are accepted,
plus "enabled": true/false to switch a channel's copying on or off (not deleted).
The copier reads channel rules from the database on every signal and every management round, so a change
applies at once - also to trades already open - without a restart.
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def main() -> int:
    from dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env")
    from sqlalchemy import select
    from sqlalchemy.orm.attributes import flag_modified

    from backend.copytrade.models import CopyTradeChannel
    from backend.copytrade.rules import DEFAULT_RULES
    from backend.data.database import async_session
    spec = json.loads(sys.argv[1])
    apply = "--apply" in sys.argv
    async with async_session() as s:
        chans = list((await s.execute(select(CopyTradeChannel))).scalars())
        if apply:
            p = Path("data") / f"ct_rules_backup_{datetime.utcnow():%Y%m%d_%H%M%S}.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({str(c.id): {"title": c.title, "enabled": c.enabled, "rules": c.rules}
                                     for c in chans}, indent=1, default=str))
            print(f"backup: {p.resolve()}")
        for part, keys in spec.items():
            keys = dict(keys)
            en = keys.pop("enabled", None)
            bad = [k for k in keys if k not in DEFAULT_RULES]
            if bad:
                print(f"  {part}: unknown keys {bad} - nothing changed for it")
                continue
            hit = [c for c in chans if part.lower() in (c.title or "").lower()]
            if len(hit) != 1:
                print(f"  {part}: {len(hit)} channels match - give a more exact name; nothing changed")
                continue
            c = hit[0]
            old = dict(c.rules or {})
            new = {**old, **keys}
            diff = {k: (old.get(k), v) for k, v in keys.items() if old.get(k) != v}
            if en is not None and bool(en) != bool(c.enabled):
                diff["enabled"] = (c.enabled, bool(en))
                if apply:
                    c.enabled = bool(en)
            print(f"  {c.title[:36]:36s} {'(no change)' if not diff else ', '.join(f'{k}: {a!r} -> {b!r}' for k, (a, b) in diff.items())}")
            if apply and any(k != "enabled" for k in diff):
                c.rules = new
                flag_modified(c, "rules")
        if apply:
            await s.commit()
            print("written")
        else:
            print("dry run - add --apply to write")
    return 0


if __name__ == "__main__":
    import backend  # noqa: F401
    raise SystemExit(asyncio.run(main()))
