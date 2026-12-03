"""
scripts/live_audit.py - what an instance is running and what it traded. Read-only.

    scripts/r.sh live live_audit.py [--since 2026-11-23]

1. account, market-data settings, how fresh the shared Databento live files are
2. every strategy slot in every saved config (enabled or not), with its timeframe and risk
3. the journal's trades since --since (strategy bot and copy trader), per-strategy totals
4. MT5's own deal history since --since, netted per position (profit + commission + swap), grouped by the
   order comment, so the totals are the broker's numbers, not the journal's
5. the demo<->live signal-sync files written since --since (which instance took what, which were copied)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def hdr(t):
    print(f"\n######## {t}", flush=True)


async def main_async(a) -> None:
    from dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env")
    from sqlalchemy import select

    from backend.core.config_schema import UserConfigV2
    from backend.data.database import async_session
    from backend.data.models import Trade, User
    from backend.data.models import UserConfigModel as UserConfig
    since = datetime.fromisoformat(a.since).replace(tzinfo=timezone.utc)
    since_naive = since.replace(tzinfo=None)

    hdr("1. account and market data")
    import MetaTrader5 as mt5
    mt5.initialize()
    ai = mt5.account_info()
    if ai:
        print(f"login {ai.login} server {ai.server} balance {ai.balance:.2f} equity {ai.equity:.2f} "
              f"currency {ai.currency}")
    print("cwd", os.getcwd())
    for k in ("MARKETDATA_SOURCE", "MARKETDATA_EXCLUDE", "MARKETDATA_DIR", "SIGNAL_SYNC", "SIGNAL_SYNC_SELF",
              "SIGNAL_SYNC_PEERS", "SIGNAL_SYNC_FOLLOW"):
        print(f"  {k}={os.getenv(k)!r}")
    try:
        from backend.marketdata import store
        from backend.marketdata.instruments import INSTRUMENTS, enabled
        print("  databento enabled for strategies:", enabled())
        for inst in INSTRUMENTS.values():
            age, lag = store.live_age(inst.future), store.live_lag(inst.future)
            if age is not None:
                print(f"  live file {inst.future:8s} age {age:7.0f}s newest minute {lag if lag is None else round(lag)}s ago")
    except Exception as e:  # noqa: BLE001
        print("  marketdata check failed:", e)

    async with async_session() as db:
        users = {u.id: u for u in (await db.execute(select(User))).scalars()}
        hdr("2. strategy slots per saved config")
        for row in (await db.execute(select(UserConfig))).scalars():
            u = users.get(row.user_id)
            try:
                cfg = UserConfigV2.from_dict(json.loads(row.config_json))
            except Exception as e:  # noqa: BLE001
                print(f"user {row.user_id}: config unreadable ({e})")
                continue
            slots = cfg.instrument_slots or []
            print(f"user {getattr(u, 'email', row.user_id)} mt5 {getattr(u, 'mt5_account', None)}: {len(slots)} slots")
            for s in slots:
                params = None
                try:
                    from backend.api.routes.backtest import STRATEGY_PARAM_SECTION
                    sec = STRATEGY_PARAM_SECTION.get(s.strategy_id)
                    params = getattr(cfg, sec, None) if sec else None
                except Exception:  # noqa: BLE001
                    pass
                tf = getattr(params, "timeframe", None) if params is not None else None
                risk = s.risk_per_trade_pct if s.risk_per_trade_pct is not None else (s.risk or {}).get("risk_per_trade_pct")
                extra = {k: v for k, v in (s.risk or {}).items() if k != "risk_per_trade_pct"}
                print(f"  {'ON ' if s.enabled else 'off'} {s.slot_id} {s.symbol:24s} {s.strategy_id:22s} tf={tf} "
                      f"risk={risk} tp1_rr={s.tp1_rr} other={json.dumps(extra)[:160]}")

        hdr(f"3. journal trades since {a.since}")
        q = select(Trade).where(Trade.entry_time >= since_naive).order_by(Trade.entry_time)
        rows = list((await db.execute(q)).scalars())
        per = defaultdict(lambda: [0, 0, 0.0])
        for t in rows:
            pnl = t.pnl or 0.0
            print(f"  {t.entry_time:%m-%d %H:%M} {t.strategy_id:22s} {t.symbol:22s} {t.direction:4s} "
                  f"in {t.entry_price} sl {t.stop_loss} tp {t.take_profit} vol {t.volume} "
                  f"out {t.exit_price} {t.exit_time and f'{t.exit_time:%m-%d %H:%M}'} pnl {pnl:+.2f} "
                  f"{t.status} {t.exit_reason} tk {t.mt5_ticket} acct {t.mt5_account}")
            k = (t.strategy_id, t.symbol)
            per[k][0] += 1
            per[k][1] += pnl > 0
            per[k][2] += pnl
        print("  -- totals by strategy x symbol (journal)")
        for (sid, sym), (n, w, p) in sorted(per.items(), key=lambda kv: kv[1][2]):
            print(f"  {sid:22s} {sym:22s} n {n:3d} wins {w:3d} pnl {p:+10.2f}")

    hdr(f"4. MT5 deals since {a.since} (broker numbers), netted per position")
    to = datetime.now(timezone.utc) + timedelta(hours=1)
    deals = None
    for args in ((since, to), (since.replace(tzinfo=None), to.replace(tzinfo=None)),
                 (int(since.timestamp()), int(to.timestamp())), (datetime(2020, 1, 1), datetime(2030, 1, 1))):
        try:
            deals = mt5.history_deals_get(date_from=args[0], date_to=args[1])
        except Exception as e:  # noqa: BLE001
            print("  history_deals_get", type(args[0]).__name__, "raised", e)
            deals = None
        print(f"  history_deals_get({type(args[0]).__name__}): {None if deals is None else len(deals)} "
              f"last_error {mt5.last_error()}")
        if deals:
            break
    deals = [d for d in (deals or []) if d.time >= int(since.timestamp())]
    pos = defaultdict(lambda: {"net": 0.0, "sym": "", "cmt": "", "t0": None, "t1": None, "dir": "", "vol": 0.0,
                               "px_in": None, "px_out": None})
    cash = 0.0
    for d in deals:
        if d.type not in (0, 1):            # balance / credit operations
            cash += d.profit
            continue
        p = pos[d.position_id]
        p["net"] += d.profit + d.commission + d.swap + getattr(d, "fee", 0.0)
        p["sym"] = d.symbol
        if d.entry == 0:                     # in
            p["cmt"] = d.comment or p["cmt"]
            p["t0"] = d.time
            p["dir"] = "BUY" if d.type == 0 else "SELL"
            p["vol"] += d.volume
            p["px_in"] = d.price
        else:
            p["t1"] = d.time
            p["px_out"] = d.price
            if not p["cmt"]:
                p["cmt"] = d.comment or ""
    grp = defaultdict(lambda: [0, 0, 0.0])
    for pid, p in sorted(pos.items(), key=lambda kv: kv[1]["t0"] or 0):
        t0 = datetime.fromtimestamp(p["t0"], timezone.utc).strftime("%m-%d %H:%M") if p["t0"] else "?"
        t1 = datetime.fromtimestamp(p["t1"], timezone.utc).strftime("%m-%d %H:%M") if p["t1"] else "open"
        print(f"  {t0} -> {t1} {p['sym']:22s} {p['dir']:4s} vol {p['vol']:.2f} in {p['px_in']} out {p['px_out']} "
              f"net {p['net']:+9.2f}  [{p['cmt']}]")
        key = (p["cmt"].split("|")[0].split(" ")[0][:18], p["sym"])
        grp[key][0] += 1
        grp[key][1] += p["net"] > 0
        grp[key][2] += p["net"]
    print("  -- totals by comment x symbol (broker)")
    for (c, sym), (n, w, net) in sorted(grp.items(), key=lambda kv: kv[1][2]):
        print(f"  {c:18s} {sym:22s} n {n:3d} wins {w:3d} net {net:+10.2f}")
    print(f"  total net {sum(v[2] for v in grp.values()):+.2f}; deposits/withdrawals {cash:+.2f}")

    hdr(f"5. signal-sync files since {a.since}")
    d = Path(os.getenv("SIGNAL_SYNC_DIR", "/opt/algoedge/shared/signal_sync"))
    for sub in sorted(d.glob("*")) if d.exists() else []:
        for f in sorted(sub.glob("*.json")):
            if f.stat().st_mtime < since.timestamp():
                continue
            try:
                j = json.loads(f.read_text())
            except Exception:  # noqa: BLE001
                continue
            print(f"  {sub.name:5s} {datetime.fromtimestamp(f.stat().st_mtime, timezone.utc):%m-%d %H:%M:%S} "
                  f"{j.get('strategy_id')} {j.get('symbol')} {j.get('direction')} entry {j.get('entry_price')} "
                  f"sl {j.get('stop_loss')} bar {j.get('bar_time')}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-11-23")
    a = ap.parse_args()
    import backend  # noqa: F401
    asyncio.run(main_async(a))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
