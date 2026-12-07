"""
scripts/r2026_prep.py - read-only facts for the 2026 research run (r2026_research.py / r2026_nfp.py):
the enabled copy channels' public usernames, each traded symbol's contract spec and current spread on
THIS instance's terminal, and the layout of the stored tick files.

    scripts/r.sh live r2026_prep.py --out /tmp/r2026_prep_live.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

# the instance app (cwd, PYTHONPATH=.) provides backend - not this checkout

SYMBOLS = ["XAUUSD", "US Tech 100", "Volatility 90 (1s) Index", "Wall Street 30"]


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    import backend  # noqa: F401 - MT5 bridge on Linux
    import MetaTrader5 as mt5
    from sqlalchemy import select

    from backend.copytrade.models import CopyTradeChannel
    from backend.data.database import async_session

    mt5.initialize()
    out = {"instance": Path.cwd().parent.name, "channels": [], "specs": {}, "ticks": {}}
    async with async_session() as s:
        for ch in (await s.execute(select(CopyTradeChannel))).scalars():
            out["channels"].append({"title": ch.title, "chat_id": ch.chat_id, "username": ch.username,
                                    "enabled": bool(ch.enabled)})
    for sym in SYMBOLS:
        info = mt5.symbol_info(sym)
        tick = mt5.symbol_info_tick(sym)
        if info is None:
            out["specs"][sym] = None
            continue
        out["specs"][sym] = {k: getattr(info, k, None) for k in (
            "point", "digits", "trade_tick_size", "trade_tick_value", "volume_min", "volume_step", "volume_max",
            "trade_contract_size", "spread")}
        if tick is not None:
            out["specs"][sym]["bid"] = tick.bid
            out["specs"][sym]["ask"] = tick.ask
            out["specs"][sym]["spread_price"] = round(tick.ask - tick.bid, 6)
    import numpy as np
    for d in sorted(Path("/opt/algoedge/ticks").glob("*/*")):
        files = sorted(d.glob("*.npz"))
        if not files:
            continue
        z = np.load(files[0])
        out["ticks"][str(d)] = {"files": len(files), "first": files[0].stem, "last": files[-1].stem,
                                "keys": {k: [str(z[k].dtype), int(z[k].shape[0])] for k in z.files}}
    Path(a.out).write_text(json.dumps(out, default=str))
    for c in out["channels"]:
        print(f"chan {c['title'][:30]:30s} {c['chat_id']} @{c['username']} enabled={c['enabled']}")
    for k, v in out["specs"].items():
        print(f"spec {k}: {v}")
    for k, v in out["ticks"].items():
        print(f"ticks {k}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
