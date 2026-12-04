"""scripts/copier_plan_check.py - read-only: what the copier WOULD do now with recent stored signals (live quotes),
plus the account's open risk per instrument and the per-instrument cap. Places nothing.

    scripts/r.sh live copier_plan_check.py
"""
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


async def main_async() -> int:
    from sqlalchemy import desc, select

    from backend.copytrade import mt5ops
    from backend.copytrade.models import CopyTradeChannel, CopyTradeSettings, CopyTradeSignal
    from backend.copytrade.parser import parse_message
    from backend.copytrade.rules import merge_rules, outside_zone_mode
    from backend.copytrade.service import CopyTradeService
    from backend.data.database import async_session
    from backend.risk.exposure import symbol_open_risk, user_symbol_cap

    svc = CopyTradeService()
    out = {"plans": [], "exposure": {}}
    async with async_session() as s:
        chans = list((await s.execute(select(CopyTradeChannel).where(CopyTradeChannel.enabled.is_(True)))).scalars())
        for ch in chans:
            st = await s.get(CopyTradeSettings, ch.user_id)
            rules = merge_rules(st.rules if st else None, ch.rules)
            rows = (await s.execute(select(CopyTradeSignal).where(
                CopyTradeSignal.channel_id == ch.id, CopyTradeSignal.kind == "OPEN",
                CopyTradeSignal.edited.is_(False)).order_by(desc(CopyTradeSignal.id)).limit(2))).scalars().all()
            for r in rows:
                pd = parse_message(r.text or "").to_dict()
                if not pd.get("symbol") and rules.get("default_symbol"):
                    pd["symbol"] = rules["default_symbol"]
                plan, why = await svc.plan_for(pd, rules)
                out["plans"].append({"channel": (ch.title or "")[:24], "msg": (r.text or "")[:40].replace("\n", " "),
                                     "mode": outside_zone_mode(rules), "type": getattr(plan, "order_type", None),
                                     "entry": getattr(plan, "entry", None), "ok": bool(plan and plan.ok),
                                     "why": (why or "")[:90], "notes": [n[:80] for n in (getattr(plan, "notes", []) or [])][:2],
                                     "risk$": getattr(plan, "risk_dollars", None)})
        cap = await user_symbol_cap(chans[0].user_id) if chans else None
    bal = await mt5ops.balance()
    for sym in ("XAUUSD", "Volatility 90 (1s) Index", "US Tech 100", "Wall Street 30", "XAGUSD"):
        risk, no_sl = await symbol_open_risk(sym)
        out["exposure"][sym] = {"open_risk": round(risk, 2), "pct": round(risk / bal * 100, 1) if bal else None,
                                "no_stop": no_sl}
    out["balance"], out["cap_pct"] = bal, cap
    print("\x40\x40B" + json.dumps(out, default=str, separators=(",", ":")) + "\x40\x40E")
    return 0


if __name__ == "__main__":
    import backend  # noqa: F401
    import MetaTrader5 as mt5
    mt5.initialize()
    raise SystemExit(asyncio.run(main_async()))
