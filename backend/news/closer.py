"""
backend/news/closer.py - close positions on the news MT5 account from the platform, fast.

Used by the News Trading and Scalping Bot pages ("Close all", "Close profitable", ...). One trip to the news terminal
for the whole batch: positions are read and closed back to back on the news thread, most profitable first, each with
IOC then FOK then RETURN filling until one is accepted.

Every close is tagged COMMENT ("AE_USER close"), so the bots treat it exactly like a close by hand on MT5 itself:
the news engine removes its pending orders and never re-arms that release; the scalper re-lays the side as usual (or
pauses, if its "a hand close pauses the bot" setting is on).

Scopes - which positions a request may touch:
    news      the news engine's (magic 7_700_000..7_799_999)
    scalper   the scalping bot's (magic 7_800_001)
    bots      both of them
    account   everything on the news account, positions opened by hand included
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

from backend.news import terminal as T

UTC = timezone.utc
COMMENT = "AE_USER close"
SCOPES = ("news", "scalper", "bots", "account")
WHICH = ("all", "profit", "loss", "buy", "sell")


def bot_of(magic: int) -> str:
    from backend.news.engine import is_news_magic
    from backend.scalper.broker import MAGIC as SCALP

    if is_news_magic(magic):
        return "news"
    if int(magic) == SCALP:
        return "scalper"
    return "manual" if int(magic) == 0 else "other"


def in_scope(magic: int, scope: str) -> bool:
    b = bot_of(magic)
    if scope == "account":
        return True
    if scope == "bots":
        return b in ("news", "scalper")
    return b == scope


def is_user_close(comment: str | None) -> bool:
    return str(comment or "").startswith("AE_USER")


def _pick(p, which: str) -> bool:
    if which == "profit":
        return float(p.profit) > 0
    if which == "loss":
        return float(p.profit) < 0
    if which == "buy":
        return int(p.type) == 0
    if which == "sell":
        return int(p.type) == 1
    return True


async def positions(scope: str = "account") -> list[dict] | None:
    """Open positions on the news account in `scope`; None when the terminal does not answer."""
    def go(mt5):
        ps = mt5.positions_get()
        if ps is None and int((mt5.last_error() or (0,))[0]) != 1:
            return None
        return [{"ticket": int(p.ticket), "symbol": p.symbol, "side": "BUY" if int(p.type) == 0 else "SELL",
                 "lots": float(p.volume), "open": float(p.price_open), "sl": float(p.sl or 0), "price": float(p.price_current),
                 "profit": round(float(p.profit) + float(getattr(p, "swap", 0) or 0), 2), "magic": int(p.magic),
                 "bot": bot_of(int(p.magic)),
                 "opened": datetime.fromtimestamp(int(p.time), UTC).isoformat()} for p in (ps or ()) if in_scope(int(p.magic), scope)]
    return await T.run(go)


async def close(scope: str, which: str = "all", cancel_orders: bool = False, symbol: str | None = None) -> dict:
    """Close the positions in `scope` that match `which` (and `symbol`); optionally remove the scope's pending orders."""
    if scope not in SCOPES or which not in WHICH:
        raise ValueError("bad scope or which")
    t0 = time.monotonic()

    def go(mt5):
        ps = mt5.positions_get()
        if ps is None and int((mt5.last_error() or (0,))[0]) != 1:
            return None
        want = [p for p in (ps or ()) if in_scope(int(p.magic), scope) and _pick(p, which)
                and (not symbol or p.symbol == symbol)]
        want.sort(key=lambda p: -float(p.profit))          # lock in the profit first
        done, failed, pnl = 0, [], 0.0
        fillings = (mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN)
        for p in want:
            buy = int(p.type) == 0
            ok, last = False, ""
            for _try in range(2):                           # a requote: one more go at the new price
                q = mt5.symbol_info_tick(p.symbol)
                if q is None:
                    last = "no price"
                    break
                for f in fillings:
                    r = mt5.order_send({"action": int(mt5.TRADE_ACTION_DEAL), "position": int(p.ticket),
                                        "symbol": p.symbol, "volume": float(p.volume),
                                        "type": int(mt5.ORDER_TYPE_SELL if buy else mt5.ORDER_TYPE_BUY),
                                        "price": float(q.bid if buy else q.ask), "deviation": 300,
                                        "magic": int(p.magic), "comment": COMMENT,
                                        "type_time": int(mt5.ORDER_TIME_GTC), "type_filling": int(f)})
                    if r is not None and r.retcode == 10009:
                        ok = True
                        break
                    last = f"{r.retcode} {r.comment}" if r is not None else str(mt5.last_error())
                    if r is not None and r.retcode not in (10030, 10004, 10021):   # not a filling/requote problem
                        break
                if ok:
                    break
            if ok:
                done += 1
                pnl += float(p.profit)
            else:
                failed.append({"ticket": int(p.ticket), "error": last})
        removed = 0
        if cancel_orders:
            for o in (mt5.orders_get() or ()):
                if in_scope(int(o.magic), scope) and (not symbol or o.symbol == symbol):
                    r = mt5.order_send({"action": int(mt5.TRADE_ACTION_REMOVE), "order": int(o.ticket)})
                    removed += r is not None and r.retcode == 10009
        return {"matched": len(want), "closed": done, "failed": failed, "pnl": round(pnl, 2), "orders_removed": removed}
    got = await T.run(go)
    if got is None:
        return {"ok": False, "error": "the news terminal did not answer", "closed": 0}
    got["ok"] = not got["failed"]
    got["seconds"] = round(time.monotonic() - t0, 2)
    return got
