"""scripts/big_losses.py - read-only: the biggest losses since a date, per strategy trade and per copied signal
(legs grouped by the copier's own records), with what was planned (stop distance x volume) vs what was lost.

    scripts/r.sh live big_losses.py --from 2026-11-23
"""
import argparse
import asyncio
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
UTC = timezone.utc


async def main_async(a) -> int:
    from sqlalchemy import select

    import MetaTrader5 as mt5
    from backend.copytrade.models import CopyTradeChannel, CopyTradeOrder, CopyTradeSignal
    from backend.data.database import async_session
    from backend.data.models import Trade, TradePosition, UserConfigModel
    from backend.mt5.executor import run_mt5

    start = datetime.fromisoformat(a.start)
    spec = {}

    async def contract(sym):
        if sym not in spec:
            i = await run_mt5(mt5.symbol_info, sym)
            spec[sym] = (float(getattr(i, "trade_contract_size", 1) or 1), float(getattr(i, "volume_min", 0) or 0),
                         float(getattr(i, "trade_tick_value", 0) or 0), float(getattr(i, "trade_tick_size", 0) or 0))
        return spec[sym]

    async def deals(tk):
        d = await run_mt5(mt5.history_deals_get, position=int(tk))
        prof = sum(float(x.profit) + float(getattr(x, "swap", 0) or 0) + float(getattr(x, "commission", 0) or 0) for x in (d or []))
        ins = [x for x in (d or []) if int(x.entry) == 0]
        outs = [x for x in (d or []) if int(x.entry) != 0]
        return prof, (float(ins[0].price), float(ins[0].volume)) if ins else (None, None), \
            (float(outs[-1].price), str(outs[-1].comment)) if outs else (None, None)

    out = {"strategy": [], "copy": []}
    async with async_session() as s:
        best = None
        for row in (await s.execute(select(UserConfigModel))).scalars():
            d = json.loads(row.config_json or "{}")
            n = sum(1 for sl in (d.get("instrument_slots") or []) if sl and sl.get("enabled", True) is not False)
            if best is None or n > best[0]:
                best = (n, row.user_id)
        uid = best[1]
        for t in (await s.execute(select(Trade).where(Trade.user_id == uid, Trade.entry_time >= start))).scalars():
            legs = list((await s.execute(select(TradePosition).where(TradePosition.parent_trade_id == t.id))).scalars())
            tot, vol, rows = 0.0, 0.0, []
            for lp in legs:
                if not lp.mt5_ticket:
                    continue
                p, (ein, v), (eout, how) = await deals(lp.mt5_ticket)
                tot += p
                vol += v or 0
                rows.append((ein, eout, how))
            if not legs or tot > -0.04 * (t.balance_before or 1e9):
                continue
            cs, vmin, tv, ts = await contract(t.symbol)
            ein = rows[0][0] if rows else t.entry_price
            plan = abs((ein or 0) - (t.stop_loss or 0)) * vol * (tv / ts if ts else cs)
            out["strategy"].append({"src": f"{t.strategy_id} | {t.symbol}", "dir": t.direction,
                                    "entry_utc": str(t.entry_time)[:16], "fill": ein, "stop": t.stop_loss,
                                    "exits": [(r[1], r[2][:24]) for r in rows], "vol": round(vol, 3), "min_lot": vmin,
                                    "lost": round(tot, 2), "planned_risk": round(plan, 2),
                                    "balance_before": t.balance_before,
                                    "pct": round(-tot / t.balance_before * 100, 1) if t.balance_before else None})
        names = {c.id: c.title for c in (await s.execute(select(CopyTradeChannel).where(CopyTradeChannel.user_id == uid))).scalars()}
        sig = defaultdict(list)
        for o in (await s.execute(select(CopyTradeOrder).where(CopyTradeOrder.user_id == uid,
                                                              CopyTradeOrder.created_at >= start))).scalars():
            if o.ticket:
                sig[o.signal_id].append(o)
        res = []
        for sid, os_ in sig.items():
            tot, plan, ex = 0.0, 0.0, []
            for o in os_:
                p, (ein, v), (eout, how) = await deals(o.ticket)
                if ein is None:
                    continue
                tot += p
                cs, vmin, tv, ts = await contract(o.symbol)
                if o.sl:
                    plan += abs(ein - o.sl) * (v or 0) * (tv / ts if ts else cs)
                ex.append((round(ein, 2), round(v or 0, 2), o.sl, eout, how[:18]))
            g = await s.get(CopyTradeSignal, sid)
            res.append({"channel": names.get(os_[0].channel_id, str(os_[0].channel_id))[:28],
                        "when": str(g.created_at)[:16] if g else "", "legs": len(ex), "lost": round(tot, 2),
                        "planned_risk": round(plan, 2), "text": ((g.text or "")[:70] if g else ""), "fills": ex[:5]})
        out["copy"] = sorted(res, key=lambda r: r["lost"])[:8]
    out["strategy"] = sorted(out["strategy"], key=lambda r: r["lost"])[:8]
    print("\x40\x40B" + json.dumps(out, default=str, separators=(",", ":")) + "\x40\x40E")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start", default="2026-11-23")
    a = ap.parse_args()
    import backend  # noqa: F401
    import MetaTrader5 as mt5
    mt5.initialize()
    raise SystemExit(asyncio.run(main_async(a)))
