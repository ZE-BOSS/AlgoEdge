"""
scripts/port_inputs.py - what this instance trades, exported for scripts/port_full.py. Read-only.

    scripts/r.sh live port_inputs.py --out /tmp/port_in_live.json [--since 2026-10-01]

Writes: the bot user's saved config (risk block + every ENABLED instrument slot, with its own risk and
strategy parameters exactly as Settings saved them) and every ENABLED copy-trading channel with its
effective copy rules and its messages since --since (copier DB + the backtester's Telegram cache).
Prints a summary of both.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
UTC = timezone.utc


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--since", default="2026-10-01")
    a = ap.parse_args()
    import backend  # noqa: F401
    from sqlalchemy import select

    from backend.copytrade import backtest as bt
    from backend.copytrade.models import CopyTradeChannel, CopyTradeSettings, CopyTradeSignal
    from backend.copytrade.rules import merge_rules
    from backend.core.config_schema import UserConfigV2
    from backend.data.database import async_session
    from backend.data.models import User, UserConfigModel
    from backend.risk.slot_book import slot_overrides_from

    since = datetime.fromisoformat(a.since).replace(tzinfo=UTC)
    inst = Path.cwd().parent.name
    out: dict = {"instance": inst, "since": a.since, "exported_at": datetime.now(UTC).isoformat()}
    async with async_session() as s:
        cfgs = (await s.execute(select(UserConfigModel))).scalars().all()
        best = None
        for row in cfgs:
            try:
                d = json.loads(row.config_json or "{}")
            except ValueError:
                continue
            n = sum(1 for sl in (d.get("instrument_slots") or []) if sl and sl.get("enabled", True) is not False)
            if best is None or n > best[0]:
                best = (n, row, d)
        if not best:
            print("no saved config")
            return 1
        n, row, raw = best
        user = await s.get(User, row.user_id)
        cfg = UserConfigV2.from_dict(json.loads(row.config_json))
        slots = []
        for sl in cfg.instrument_slots or []:
            if not sl.enabled:
                continue
            slots.append({"slot_id": sl.slot_id, "symbol": sl.symbol, "strategy_id": sl.strategy_id,
                          "strategy_params": dict(sl.strategy_params_override or {}),
                          "use_measured_params": bool(sl.use_measured_params),
                          "tp1_rr": sl.tp1_rr, "tp_count": sl.tp_count, "risk": slot_overrides_from(sl)})
        out["user_id"] = row.user_id
        out["user_email"] = getattr(user, "email", None)
        out["risk"] = raw.get("risk") or {}
        out["slots"] = slots
        print(f"[{inst}] user {out['user_email']} - {len(slots)} enabled slots of {len(cfg.instrument_slots or [])}")
        r = out["risk"]
        print("  account risk: " + ", ".join(f"{k}={r.get(k)!r}" for k in (
            "risk_per_trade_pct", "sizing_basis", "max_concurrent_positions", "max_positions_per_symbol",
            "max_daily_drawdown_pct", "max_weekly_drawdown_pct", "max_risk_hard_cap_pct", "tp_count", "tp1_rr",
            "be_mode", "trail_mode", "use_strategy_exit_defaults", "min_rr")))
        for sl in slots:
            print(f"  slot {sl['strategy_id']:28s} {sl['symbol']:28s} risk {json.dumps(sl['risk'])[:110]} "
                  f"measured={sl['use_measured_params']} params={json.dumps(sl['strategy_params'])[:80]}")

        st = await s.get(CopyTradeSettings, row.user_id)
        chans = (await s.execute(select(CopyTradeChannel).where(CopyTradeChannel.user_id == row.user_id))).scalars().all()
        out["copy_enabled_global"] = bool(getattr(st, "enabled", True)) if st else None
        out["channels"] = []
        for ch in chans:
            if not ch.enabled:
                continue
            rules = merge_rules(st.rules if st else None, ch.rules)
            msgs = {}
            for m in (await s.execute(select(CopyTradeSignal).where(
                    CopyTradeSignal.channel_id == ch.id,
                    CopyTradeSignal.created_at >= since.replace(tzinfo=None)))).scalars():
                msgs[int(m.msg_id)] = {"id": int(m.msg_id), "date": m.created_at.replace(tzinfo=UTC).isoformat(),
                                       "text": m.text or "", "reply_to": int(m.reply_to) if m.reply_to else None,
                                       "from_admin": True}
            p = bt._cache_path(ch.chat_id)
            first_cache = None
            if p.exists():
                cm = json.loads(p.read_text())
                for m in cm.get("messages") or []:
                    if datetime.fromisoformat(m["date"]) >= since:
                        msgs.setdefault(int(m["id"]), m)
                ds = [m["date"] for m in cm.get("messages") or []]
                first_cache = min(ds)[:10] if ds else None
            allm = sorted(msgs.values(), key=lambda m: m["id"])
            out["channels"].append({"id": ch.id, "chat_id": ch.chat_id, "title": ch.title, "rules": rules,
                                    "messages": allm, "first_cache": first_cache})
            print(f"  channel {ch.title[:40]:40s} risk {rules.get('risk_pct')}% legs {rules.get('max_legs')} "
                  f"BE@TP{rules.get('be_after_tp')} stop x{rules.get('sl_fraction')} | {len(allm)} msgs since {a.since}, "
                  f"cache from {first_cache}")
    Path(a.out).write_text(json.dumps(out, default=str))
    print(f"  -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
