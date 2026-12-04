"""
scripts/pfr_selftest.py - run the Portfolio Report exactly as the page does, against an instance, read-only.

    scripts/r.sh live pfr_selftest.py --from 2026-11-01

Uses the instance's saved Settings (the config with the most slots, as the bot's), its copy channels and its MT5 bars.
Telegram is NOT touched: channel history comes from the copy backtester's cache file plus the copier's own store.
Redis is not written (the Backtester's shared status is left alone). The report is saved under /tmp/pfr_selftest.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
UTC = timezone.utc


async def main_async(a) -> int:
    from sqlalchemy import select

    import backend.api.routes.backtest as bt
    from backend.backtester import portfolio_report as PR
    from backend.backtester import portfolio_report_run as pr
    from backend.copytrade import backtest as ctbt
    from backend.data.database import async_session
    from backend.data.models import User, UserConfigModel

    bt.HAS_REDIS = False
    pr.REPORT_DIR = Path("/tmp/pfr_selftest")

    async def cached_history(user_id, chat_id, days, refresh=False):
        p = ctbt._cache_path(chat_id)
        if not p.exists():
            raise RuntimeError("no cache")
        c = json.loads(p.read_text())
        return {"messages": c.get("messages") or []}

    ctbt.channel_history = cached_history

    async with async_session() as s:
        best = None
        for row in (await s.execute(select(UserConfigModel))).scalars():
            try:
                d = json.loads(row.config_json or "{}")
            except ValueError:
                continue
            n = sum(1 for sl in (d.get("instrument_slots") or []) if sl and sl.get("enabled", True) is not False)
            if best is None or n > best[0]:
                best = (n, row.user_id)
        user = await s.get(User, best[1])
    start = datetime.fromisoformat(a.start).replace(tzinfo=UTC)
    end = datetime.now(UTC)
    t0 = time.time()
    stages = []

    def progress(msg, p):
        stages.append(msg)
        print(f"  [{time.time() - t0:6.1f}s] {p * 100:5.1f}%  {msg}", flush=True)

    # the API's event loop must stay responsive while the report runs: measure the worst stall
    stall = {"max": 0.0}

    async def ticker():
        last = time.time()
        while True:
            await asyncio.sleep(0.2)
            now = time.time()
            stall["max"] = max(stall["max"], now - last - 0.2)
            last = now

    tk = asyncio.create_task(ticker())
    rep = await pr.run(user, start, end, a.balance, 20.0, include_slots=not a.no_slots, include_channels=True,
                       title="selftest", progress=progress)
    tk.cancel()
    took = time.time() - t0
    rid = pr.save(user.id, rep)
    back = pr.load(user.id, rid)
    assert back and back["id"] == rid
    assert pr.listing(user.id)[0]["id"] == rid
    pdf1 = PR.render_pdf(back, True)
    pdf2 = PR.render_pdf(back, False)
    assert pdf1[:4] == b"%PDF" and pdf2[:4] == b"%PDF"
    V = rep["versions"]
    for k, v in V.items():                         # money per source adds up to the version's profit
        tot = sum((s["pnl"].get(k) or 0) for s in rep["sources"])
        assert abs(tot - (v["metrics"]["end"] - a.balance)) < 1 + 1e-6 * abs(tot), (k, tot, v["metrics"]["end"])
    n = V.get("N")
    if n:                                          # N: every trade's dollars = R x fixed risk, summing to the profit
        s_usd = sum(t["pnl_usd"] for t in rep["trades"])
        assert abs(s_usd - (n["metrics"]["end"] - a.balance)) < 1 + 1e-6 * abs(s_usd), (s_usd, n["metrics"]["end"])
        assert abs(sum(n["series"]["months_usd"].values()) - (n["metrics"]["end"] - a.balance)) < 1
    out = {"user": user.email, "took_s": round(took, 1), "worst_event_loop_stall_s": round(stall["max"], 2),
           "trades": rep["all"].get("trades"), "net_r": rep["all"].get("net_r"), "win_rate": rep["all"].get("win_rate"),
           "sources": len(rep["sources"]), "slots": (rep["meta"].get("slots") or {}).get("slots"),
           "engine_trades": (rep["meta"].get("slots") or {}).get("engine_trades"),
           "channels": [{k: c[k] for k in ("title", "messages", "signals", "trades", "first_message")} for c in rep["meta"]["channels"]],
           "versions": {k: {"end": round(v["metrics"]["end"]), "dd": v["metrics"]["max_dd_pct"]} for k, v in V.items()},
           "pdf_kb": [len(pdf1) // 1024, len(pdf2) // 1024], "report_id": rid}
    print("\x40\x40B" + json.dumps(out, default=str) + "\x40\x40E")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start", default="2026-11-01")
    ap.add_argument("--balance", type=float, default=10000.0)
    ap.add_argument("--no-slots", action="store_true")
    a = ap.parse_args()
    import backend  # noqa: F401
    import MetaTrader5 as mt5
    mt5.initialize()
    return asyncio.run(main_async(a))


if __name__ == "__main__":
    raise SystemExit(main())
