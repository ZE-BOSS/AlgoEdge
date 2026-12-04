"""
scripts/live_vs_bt.py - what the account actually did vs what the backtest says it should have done, same window.

    scripts/r.sh live live_vs_bt.py --from 2026-11-20

Read-only. Live side: MT5 deal history (every position, bot / copy / manual by its comment), account balance, the
bot's skipped strategy signals (Signal.skip_reason) and the copier's skipped channel signals (CopyTradeSignal.status).
Backtest side: the Portfolio Report's own sources (enabled slots on saved Settings + each copy channel on its rules)
over the same window. Trades are matched by source, side and entry time. Telegram is not touched (the copier's own
store + the backtest cache). Prints one JSON block between @@B / @@E.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
UTC = timezone.utc


def _r(x, n=2):
    return None if x is None else round(float(x), n)


async def live_side(user, start: datetime, slots: dict, chan_by_mod: dict) -> dict:
    import MetaTrader5 as mt5
    from backend.mt5.data_fetcher import detect_server_utc_offset_hours
    from backend.mt5.executor import run_mt5

    off = 0.0
    try:
        off = float(detect_server_utc_offset_hours() or 0.0)
    except Exception:  # noqa: BLE001
        pass
    now = datetime.now(UTC)
    deals, how = None, ""
    for label, a, b in (("naive", start.replace(tzinfo=None), now.replace(tzinfo=None) + timedelta(hours=3)),
                        ("aware", start, now + timedelta(hours=3)),
                        ("server", start.replace(tzinfo=None) + timedelta(hours=off),
                         now.replace(tzinfo=None) + timedelta(hours=off + 3))):
        try:
            d = await run_mt5(mt5.history_deals_get, a, b)
        except Exception:  # noqa: BLE001
            d = None
        if d:
            deals, how = d, label
            break
    acct = await run_mt5(mt5.account_info)
    out = {"deals_query": how or "none returned", "server_utc_offset_h": off,
           "balance_now": _r(getattr(acct, "balance", None)), "equity_now": _r(getattr(acct, "equity", None))}
    if not deals:
        deals, how = await _deals_by_ticket(user, start, run_mt5, mt5)
        out["deals_query"] = how
    if not deals:
        return out
    pos = defaultdict(lambda: {"in": None, "out": [], "profit": 0.0, "vol": 0.0})
    cash = []
    for d in deals:
        t = datetime.fromtimestamp(int(d.time), UTC) - timedelta(hours=off)
        if int(d.type) not in (0, 1):                      # balance / credit / bonus etc.
            cash.append((t, float(d.profit), int(d.type), str(d.comment)[:20]))
            continue
        p = pos[int(d.position_id)]
        net = float(d.profit) + float(getattr(d, "swap", 0) or 0) + float(getattr(d, "commission", 0) or 0) + \
            float(getattr(d, "fee", 0) or 0)
        p["profit"] += net
        if int(d.entry) == 0:
            p["in"] = {"t": t, "side": "BUY" if int(d.type) == 0 else "SELL", "price": float(d.price),
                       "sym": d.symbol, "magic": int(d.magic), "comment": str(d.comment), "vol": float(d.volume)}
        else:
            p["out"].append({"t": t, "price": float(d.price), "comment": str(d.comment)})
    rows = []
    for pid, p in pos.items():
        if not p["in"] or p["in"]["t"] < start:
            continue
        c = p["in"]["comment"]
        if c.startswith("AE_CT"):
            try:
                mod = int(c[5:].split("_")[0])
            except ValueError:
                mod = -1
            src = "COPY | " + chan_by_mod.get(mod, f"channel {mod}")
            kind = "copy"
            sig = "_".join(c.split("_")[:2])
        elif c.startswith("AE_TP") or p["in"]["magic"] == 1011:
            sig = None
            slot = c.split("_")[-1] if "_" in c else ""
            src = next((v for k, v in slots.items() if k.startswith(slot)), f"strategy slot {slot}") if slot else "strategy ?"
            kind = "strategy"
        else:
            src, kind = "MANUAL | " + p["in"]["sym"], "manual"
        if kind != "copy":
            sig = None
        rows.append({"pid": pid, "sig": sig, "src": src, "kind": kind, "sym": p["in"]["sym"], "side": p["in"]["side"],
                     "t_in": p["in"]["t"], "t_out": max((o["t"] for o in p["out"]), default=None),
                     "open": not p["out"], "usd": p["profit"], "vol": p["in"]["vol"]})
    rows.sort(key=lambda r: r["t_out"] or now)
    deposits = sum(x[1] for x in cash if x[0] >= start)
    closed_pnl = sum(r["usd"] for r in rows if not r["open"])
    bal0 = (out["balance_now"] or 0) - closed_pnl - deposits
    # realised balance path (deposits/withdrawals applied when they happened), worst fall from a high
    ev = [(r["t_out"], r["usd"], "t") for r in rows if not r["open"]] + [(x[0], x[1], "c") for x in cash if x[0] >= start]
    ev.sort(key=lambda e: e[0])
    bal, peak, worst, worst_at = bal0, bal0, 0.0, None
    daily = defaultdict(float)
    for t, v, k in ev:
        bal += v
        if k == "t":
            daily[t.date().isoformat()] += v
        if bal > peak:
            peak = bal
        dd = (peak - bal) / peak * 100 if peak > 0 else 0
        if dd > worst:
            worst, worst_at = dd, t.isoformat()[:16]
    by = defaultdict(lambda: {"n": 0, "w": 0, "usd": 0.0, "open": 0})
    for r in rows:
        b = by[r["src"]]
        if r["open"]:
            b["open"] += 1
            continue
        b["n"] += 1
        b["w"] += r["usd"] > 0
        b["usd"] += r["usd"]
    out.update({"balance_at_start": _r(bal0), "deposits_withdrawals": _r(deposits), "closed_pnl": _r(closed_pnl),
                "floating_now": _r((out["equity_now"] or 0) - (out["balance_now"] or 0)),
                "worst_fall_realised_pct": _r(worst, 1), "worst_fall_at": worst_at,
                "by_kind": {k: _r(sum(r["usd"] for r in rows if r["kind"] == k and not r["open"]))
                            for k in ("strategy", "copy", "manual")},
                "by_source": {s: {**v, "usd": _r(v["usd"])} for s, v in sorted(by.items(), key=lambda kv: kv[1]["usd"])},
                "daily": {d: _r(v) for d, v in sorted(daily.items())},
                "cash": [(x[0].isoformat()[:16], _r(x[1]), x[2], x[3]) for x in cash if x[0] >= start]})
    # the worst days by source, and the biggest single-signal results (copy legs of one message grouped) as % of the
    # balance just before - says whether a signal really risked its set %
    worst_days = sorted(daily, key=lambda d: daily[d])[:3]
    wd = {d: defaultdict(float) for d in worst_days}
    for r in rows:
        if not r["open"] and r["t_out"].date().isoformat() in wd:
            wd[r["t_out"].date().isoformat()][r["src"]] += r["usd"]
    out["worst_days_by_source"] = {d: {k: _r(v) for k, v in sorted(m.items(), key=lambda kv: kv[1])[:6]}
                                   for d, m in wd.items()}
    path, b = [], bal0
    for t, v, k in ev:
        path.append((t, b))
        b += v
    grp = defaultdict(lambda: {"usd": 0.0, "legs": 0, "t": None, "src": ""})
    for r in rows:
        if r["open"]:
            continue
        key = r.get("sig") or r["pid"]
        g = grp[key]
        g["usd"] += r["usd"]
        g["legs"] += 1
        g["src"] = r["src"]
        g["t"] = min(g["t"] or r["t_out"], r["t_out"])
        g["side"] = r["side"]
        g["sym"] = r["sym"]
    def bal_before(t):
        x = bal0
        for tt, bb in path:
            if tt >= t:
                break
            x = bb
        return x
    big = sorted(grp.values(), key=lambda g: g["usd"])[:10]
    out["worst_signals"] = [{"src": g["src"][:34], "when": g["t"].isoformat()[:16], "legs": g["legs"], "usd": _r(g["usd"]),
                             "pct_of_balance": _r(-g["usd"] / bal_before(g["t"]) * 100, 1) if bal_before(g["t"]) else None}
                            for g in big]
    out["_rows"] = rows
    return out


async def _deals_by_ticket(user, start: datetime, run_mt5, mt5):
    """The bridge returns nothing for a date-range deal query on this terminal; per-position queries work (the copier
    uses them). Tickets come from the bot's own records (Trade, TradePosition) and the copier's orders."""
    from sqlalchemy import select

    from backend.copytrade.models import CopyTradeOrder
    from backend.data.database import async_session
    from backend.data.models import Trade, TradePosition

    tickets = set()
    since = start.replace(tzinfo=None) - timedelta(days=1)
    async with async_session() as s:
        for t in (await s.execute(select(Trade).where(Trade.user_id == user.id, Trade.entry_time >= since))).scalars():
            if t.mt5_ticket:
                tickets.add(int(t.mt5_ticket))
            for lp in (await s.execute(select(TradePosition).where(TradePosition.parent_trade_id == t.id))).scalars():
                if lp.mt5_ticket:
                    tickets.add(int(lp.mt5_ticket))
        for o in (await s.execute(select(CopyTradeOrder).where(CopyTradeOrder.user_id == user.id,
                                                              CopyTradeOrder.created_at >= since))).scalars():
            if o.ticket:
                tickets.add(int(o.ticket))
    deals = []
    for tk in sorted(tickets):
        try:
            d = await run_mt5(mt5.history_deals_get, position=tk)
        except Exception:  # noqa: BLE001
            d = None
        deals.extend(d or [])
    return deals, f"per ticket ({len(tickets)} tickets, {len(deals)} deals; manual trades not included)"


async def skips(user_id: str, start: datetime) -> dict:
    from sqlalchemy import select

    from backend.copytrade.models import CopyTradeChannel, CopyTradeSignal
    from backend.data.database import async_session
    from backend.data.models import Signal

    out = {"strategy": {}, "copy": {}}
    async with async_session() as s:
        st = defaultdict(Counter)
        acted = Counter()
        for g in (await s.execute(select(Signal).where(Signal.user_id == user_id,
                                                       Signal.created_at >= start.replace(tzinfo=None)))).scalars():
            k = f"{g.strategy_id} | {g.symbol}"
            if g.acted_on:
                acted[k] += 1
            else:
                st[k][(g.skip_reason or "no reason recorded")[:70]] += 1
        out["strategy"] = {k: {"taken": acted[k], "skipped": sum(st[k].values()), "why": st[k].most_common(4)}
                           for k in set(st) | set(acted)}
        names = {c.id: c.title for c in (await s.execute(select(CopyTradeChannel).where(
            CopyTradeChannel.user_id == user_id))).scalars()}
        cs = defaultdict(Counter)
        for g in (await s.execute(select(CopyTradeSignal).where(CopyTradeSignal.user_id == user_id,
                                                                CopyTradeSignal.kind == "OPEN",
                                                                CopyTradeSignal.created_at >= start.replace(tzinfo=None)))).scalars():
            k = names.get(g.channel_id, str(g.channel_id))
            placed = g.status in ("EXECUTED", "PARTIAL", "CLOSED") or "legs placed" in (g.detail or "")
            why = "TAKEN" if placed else f"{g.status}: {(g.detail or '')[:60]}"
            cs[k][why] += 1
        out["copy"] = {k: {"open_msgs": sum(v.values()), "taken": v.get("TAKEN", 0),
                           "not_taken": [x for x in v.most_common(8) if x[0] != "TAKEN"][:5]}
                       for k, v in cs.items()}
    return out


async def main_async(a) -> int:
    from sqlalchemy import select

    import backend.api.routes.backtest as bt
    from backend.backtester import portfolio_report_run as pr
    from backend.copytrade import backtest as ctbt
    from backend.copytrade.models import CopyTradeChannel
    from backend.core.config_schema import UserConfigV2
    from backend.data.database import async_session
    from backend.data.models import User, UserConfigModel

    bt.HAS_REDIS = False

    async def cached_history(user_id, chat_id, days, refresh=False):
        p = ctbt._cache_path(chat_id)
        if not p.exists():
            raise RuntimeError("no cache")
        return {"messages": json.loads(p.read_text()).get("messages") or []}

    ctbt.channel_history = cached_history
    start = datetime.fromisoformat(a.start).replace(tzinfo=UTC)
    async with async_session() as s:
        best = None
        for row in (await s.execute(select(UserConfigModel))).scalars():
            try:
                d = json.loads(row.config_json or "{}")
            except ValueError:
                continue
            n = sum(1 for sl in (d.get("instrument_slots") or []) if sl and sl.get("enabled", True) is not False)
            if best is None or n > best[0]:
                best = (n, row.user_id, d)
        user = await s.get(User, best[1])
        cfg = UserConfigV2.from_dict(best[2])
        chans = list((await s.execute(select(CopyTradeChannel).where(CopyTradeChannel.user_id == user.id))).scalars())
    slots = {sl.slot_id: f"{sl.strategy_id} | {sl.symbol}" for sl in (cfg.instrument_slots or [])}
    chan_by_mod = {c.id % 1000: (c.title or str(c.chat_id)) for c in chans}

    live = await live_side(user, start, slots, chan_by_mod)
    sk = await skips(user.id, start)
    rows = live.pop("_rows", [])

    if a.live_only:
        print("\x40\x40B" + json.dumps({"live": {k: live.get(k) for k in ("balance_at_start", "balance_now", "closed_pnl",
              "worst_fall_realised_pct", "worst_days_by_source", "worst_signals")}}, default=str, separators=(",", ":")) + "\x40\x40E")
        return 0
    end = datetime.now(UTC)
    t_s, risk_s, _ = await pr.strategies_from_settings(user, start, end, live.get("balance_at_start") or 10000.0)
    t_c, risk_c, info = await pr.channels(user.id, None, start)
    risk = {**risk_s, **risk_c}
    bal0 = live.get("balance_at_start") or 10000.0
    bts = sorted(t_s + t_c, key=lambda t: t["t_in"])

    def norm(src):
        return src.encode("ascii", "ignore").decode().strip().lower()

    used = set()
    per = defaultdict(lambda: {"bt_n": 0, "bt_r": 0.0, "bt_usd": 0.0, "matched": 0, "missed": 0, "missed_r": 0.0,
                               "matched_bt_usd": 0.0, "matched_live_usd": 0.0})
    for t in bts:
        p = per[t["src"]]
        usd = t["r"] * risk.get(t["src"], 0) / 100 * bal0
        p["bt_n"] += 1
        p["bt_r"] += t["r"]
        p["bt_usd"] += usd
        win = 45 * 60 if t["kind"] == "Strategy" else 30 * 60
        hit = None
        for r in rows:
            if r["pid"] in used or norm(r["src"]) != norm(t["src"]) or r["side"] != (t.get("side") or "").upper():
                continue
            if abs(r["t_in"].timestamp() - t["t_in"]) <= win:
                hit = r
                break
        if hit:
            used.add(hit["pid"])
            p["matched"] += 1
            p["matched_bt_usd"] += usd
            if not hit["open"]:
                p["matched_live_usd"] += hit["usd"]
        else:
            p["missed"] += 1
            p["missed_r"] += t["r"]
    extra = Counter(r["src"] for r in rows if r["pid"] not in used and r["kind"] != "manual")
    res = {"user": user.email, "window": [a.start, end.isoformat()[:16]], "live": live, "skips": sk,
           "backtest": {"trades": len(bts), "net_r": _r(sum(t["r"] for t in bts)),
                        "usd_at_set_risk_on_start_balance": _r(sum(t["r"] * risk.get(t["src"], 0) / 100 * bal0 for t in bts)),
                        "channels": [{k: c[k] for k in ("title", "messages", "signals", "trades")} for c in info]},
           "match": {s: {k: _r(v) for k, v in d.items()} for s, d in sorted(per.items())},
           "live_only": dict(extra)}
    print("\x40\x40B" + json.dumps(res, default=str, separators=(",", ":")) + "\x40\x40E")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start", default="2026-11-20")
    ap.add_argument("--live-only", action="store_true")
    a = ap.parse_args()
    import backend  # noqa: F401
    import MetaTrader5 as mt5
    mt5.initialize()
    return asyncio.run(main_async(a))


if __name__ == "__main__":
    raise SystemExit(main())
