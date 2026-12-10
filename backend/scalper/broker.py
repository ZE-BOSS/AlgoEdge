"""The two books the Scalping Bot trades on, behind one interface.

    PaperBroker  the rules on the live prices, nothing sent anywhere: stop orders fill at the tick that reaches them,
                 stops at the tick that crosses them
    LiveBroker   the news MT5 account (backend/news/terminal.py), every order tagged with MAGIC

Both report positions as {"ticket", "side" ("B"/"S"), "lots", "open", "sl", "open_time", "profit"}, orders as
{"ticket", "side", "price", "lots"}, and hand back every position that closed since the last call as
{"ticket", "side", "lots", "open", "close", "open_time", "close_time", "pnl", "reason"} with reason one of
trail (stopped in profit), stop (stopped at a loss), hand (closed by a person), flat (closed by the bot), stopout.
"""
from __future__ import annotations

import itertools
import time
from datetime import datetime, timezone
from backend.news import terminal as T

UTC = timezone.utc
MAGIC = 7_800_001                       # outside the news range (7_700_000..7_799_999) and the strategies' range
COMMENT = "AE_SCALP"
MANUAL_REASONS = (0, 1, 2)              # DEAL_REASON_CLIENT, _MOBILE, _WEB


def _now() -> datetime:
    return datetime.now(UTC)


class PaperBroker:
    live = False

    def __init__(self, contract: float = 100.0) -> None:
        self.contract = float(contract)
        self.pos: list[dict] = []
        self.ords: list[dict] = []
        self.closed: list[dict] = []
        self.bid = self.ask = None
        self._ids = itertools.count(1)

    def _close(self, p: dict, px: float, reason: str) -> None:
        pnl = ((px - p["open"]) if p["side"] == "B" else (p["open"] - px)) * p["lots"] * self.contract
        if reason == "sl":
            reason = "trail" if pnl > 0 else "stop"
        self.closed.append({**{k: p[k] for k in ("ticket", "side", "lots", "open", "open_time")}, "close": px,
                            "close_time": _now(), "pnl": round(pnl, 2), "reason": reason})

    async def on_tick(self, bid: float, ask: float) -> None:
        self.bid, self.ask = float(bid), float(ask)
        still = []
        for o in self.ords:
            if (o["side"] == "B" and ask >= o["price"]) or (o["side"] == "S" and bid <= o["price"]):
                e = max(o["price"], ask) if o["side"] == "B" else min(o["price"], bid)
                self.pos.append({"ticket": o["ticket"], "side": o["side"], "lots": o["lots"], "open": e,
                                 "sl": e - o["sl_dist"] if o["side"] == "B" else e + o["sl_dist"],
                                 "open_time": _now(), "profit": 0.0})
            else:
                still.append(o)
        self.ords = still
        keep = []
        for p in self.pos:
            if p["side"] == "B" and bid <= p["sl"]:
                self._close(p, min(p["sl"], bid), "sl")
            elif p["side"] == "S" and ask >= p["sl"]:
                self._close(p, max(p["sl"], ask), "sl")
            else:
                p["profit"] = ((bid - p["open"]) if p["side"] == "B" else (p["open"] - ask)) * p["lots"] * self.contract
                keep.append(p)
        self.pos = keep

    async def snapshot(self) -> tuple[list[dict], list[dict]] | None:
        return [dict(p) for p in self.pos], [dict(o) for o in self.ords]

    def take_closed(self) -> list[dict]:
        out, self.closed = self.closed, []
        return out

    async def place(self, symbol: str, orders: list[tuple[str, float, float]], sl_dist: float, spec: dict) -> int:
        for side, px, lots in orders:
            self.ords.append({"ticket": next(self._ids), "side": side, "price": float(px), "lots": float(lots),
                              "sl_dist": float(sl_dist)})
        return len(orders)

    async def cancel(self, tickets: list[int]) -> None:
        drop = set(tickets)
        self.ords = [o for o in self.ords if o["ticket"] not in drop]

    async def modify(self, symbol: str, moves: list[tuple[int, float]]) -> int:
        by = dict(moves)
        for p in self.pos:
            if p["ticket"] in by:
                p["sl"] = by[p["ticket"]]
        return len(moves)

    async def close(self, symbol: str, tickets: list[int], reason: str = "flat") -> int:
        drop = set(tickets)
        n = 0
        for p in [p for p in self.pos if p["ticket"] in drop]:
            self._close(p, self.bid if p["side"] == "B" else self.ask, reason)
            n += 1
        self.pos = [p for p in self.pos if p["ticket"] not in drop]
        return n

    async def account(self) -> dict | None:
        return None


class LiveBroker:
    live = True

    def __init__(self) -> None:
        self.known: dict[int, dict] = {}        # open positions last seen
        self.gone: dict[int, float] = {}        # disappeared, closing deal not read yet
        self.closed: list[dict] = []

    async def on_tick(self, bid: float, ask: float) -> None:
        return None

    async def snapshot(self) -> tuple[list[dict], list[dict]] | None:
        def go(mt5):
            rp, ro = mt5.positions_get(), mt5.orders_get()
            if (rp is None or ro is None) and int((mt5.last_error() or (0,))[0]) != 1:
                return None
            ps = [{"ticket": int(p.ticket), "side": "B" if int(p.type) == 0 else "S", "lots": float(p.volume),
                   "open": float(p.price_open), "sl": float(p.sl or 0), "symbol": p.symbol,
                   "open_time": datetime.fromtimestamp(int(p.time), UTC), "profit": float(p.profit)}
                  for p in (rp or ()) if int(p.magic) == MAGIC]
            os_ = [{"ticket": int(o.ticket), "side": "B" if int(o.type) == 4 else "S", "price": float(o.price_open),
                    "lots": float(o.volume_current), "symbol": o.symbol}
                   for o in (ro or ()) if int(o.magic) == MAGIC and int(o.type) in (4, 5)]
            return ps, os_
        got = await T.run(go)
        if got is None:
            return None
        ps, os_ = got
        cur = {p["ticket"]: p for p in ps}
        for tk in self.known:
            if tk not in cur and tk not in self.gone:
                self.gone[tk] = time.monotonic()
        if self.gone:
            await self._resolve()
        self.known.update(cur)
        return ps, os_

    async def _resolve(self) -> None:
        tickets = list(self.gone)

        def go(mt5):
            out = {}
            for tk in tickets:
                ds = mt5.history_deals_get(position=int(tk)) or ()
                outs = [d for d in ds if int(d.entry) in (1, 2, 3)]
                if not outs:
                    continue
                net = sum(float(d.profit) + float(d.commission) + float(d.swap) + float(getattr(d, "fee", 0) or 0)
                          for d in ds)
                reason = int(outs[-1].reason)
                if str(getattr(outs[-1], "comment", "") or "").startswith("AE_USER"):
                    reason = 0                   # the platform's close buttons: a hand close
                out[int(tk)] = {"reason": reason, "net": round(net, 2), "price": float(outs[-1].price),
                                "time": datetime.fromtimestamp(int(outs[-1].time), UTC)}
            return out
        how = await T.run(go) or {}
        for tk in tickets:
            h = how.get(tk)
            if h is None and time.monotonic() - self.gone[tk] < 10:
                continue
            k = self.known.pop(tk)
            self.gone.pop(tk)
            if h is None:
                h = {"reason": -1, "net": 0.0, "price": None, "time": _now()}
            r = h["reason"]
            reason = ("hand" if r in MANUAL_REASONS else "flat" if r == 3 else "stopout" if r == 6
                      else "trail" if h["net"] > 0 else "stop")
            self.closed.append({"ticket": tk, "side": k["side"], "lots": k["lots"], "open": k["open"],
                                "open_time": k["open_time"], "close": h["price"], "close_time": h["time"],
                                "pnl": h["net"], "reason": reason})

    def take_closed(self) -> list[dict]:
        out, self.closed = self.closed, []
        return out

    async def place(self, symbol: str, orders: list[tuple[str, float, float]], sl_dist: float, spec: dict) -> int:
        ts, dg = float(spec["tick_size"]), int(spec["digits"])
        rnd = lambda p: round(round(p / ts) * ts, dg)  # noqa: E731

        def go(mt5):
            q = mt5.symbol_info_tick(symbol)
            if q is None:
                return 0
            gap = max(float(spec.get("stops_level") or 0) * float(spec.get("point") or ts), 2 * ts)
            lo_b = min((p for s, p, v in orders if s == "B"), default=None)
            hi_s = max((p for s, p, v in orders if s == "S"), default=None)
            up = max(0.0, float(q.ask) + gap - lo_b) if lo_b is not None else 0.0
            dn = max(0.0, hi_s - (float(q.bid) - gap)) if hi_s is not None else 0.0
            n = 0
            for s, p, v in orders:
                p = p + up if s == "B" else p - dn
                r = mt5.order_send({"action": int(mt5.TRADE_ACTION_PENDING),
                                    "type": int(mt5.ORDER_TYPE_BUY_STOP if s == "B" else mt5.ORDER_TYPE_SELL_STOP),
                                    "symbol": symbol, "volume": float(v), "price": float(rnd(p)),
                                    "sl": float(rnd(p - sl_dist if s == "B" else p + sl_dist)), "tp": 0.0,
                                    "magic": MAGIC, "comment": COMMENT, "type_time": int(mt5.ORDER_TIME_GTC),
                                    "type_filling": int(mt5.ORDER_FILLING_RETURN)})
                n += r is not None and r.retcode in (10008, 10009)
            return n
        return int(await T.run(go) or 0)

    async def cancel(self, tickets: list[int]) -> None:
        if not tickets:
            return

        def go(mt5):
            for tk in tickets:
                mt5.order_send({"action": int(mt5.TRADE_ACTION_REMOVE), "order": int(tk)})
        await T.run(go)

    async def modify(self, symbol: str, moves: list[tuple[int, float]]) -> int:
        def go(mt5):
            n = 0
            for tk, sl in moves:
                r = mt5.order_send({"action": int(mt5.TRADE_ACTION_SLTP), "position": int(tk), "symbol": symbol,
                                    "sl": float(sl), "tp": 0.0, "magic": MAGIC})
                n += r is not None and r.retcode == 10009
            return n
        return int(await T.run(go) or 0)

    async def close(self, symbol: str, tickets: list[int]) -> int:
        if not tickets:
            return 0
        want = set(tickets)

        def go(mt5):
            n = 0
            for p in [p for p in (mt5.positions_get() or ()) if int(p.magic) == MAGIC and int(p.ticket) in want]:
                t = mt5.symbol_info_tick(p.symbol)
                buy = int(p.type) == 0
                for filling in (mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN):
                    r = mt5.order_send({"action": int(mt5.TRADE_ACTION_DEAL), "position": int(p.ticket),
                                        "symbol": p.symbol, "volume": float(p.volume),
                                        "type": int(mt5.ORDER_TYPE_SELL if buy else mt5.ORDER_TYPE_BUY),
                                        "price": float(t.bid if buy else t.ask), "deviation": 200, "magic": MAGIC,
                                        "comment": f"{COMMENT} flat", "type_time": int(mt5.ORDER_TIME_GTC),
                                        "type_filling": int(filling)})
                    if r is not None and r.retcode == 10009:
                        n += 1
                        break
            return n
        return int(await T.run(go) or 0)

    async def account(self) -> dict | None:
        a = await T.call("account_info")
        if a is None:
            return None
        return {"login": int(a.login), "server": a.server, "balance": float(a.balance), "equity": float(a.equity)}


def snapshot_symbol(items: list[dict], symbol: str) -> list[dict]:
    """Live snapshots cover the whole account (MAGIC is the bot's); keep the traded symbol's."""
    return [x for x in items if x.get("symbol", symbol) == symbol]
