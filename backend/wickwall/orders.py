"""
backend/wickwall/orders.py - order actions for the Manual Trading page, on the instance's MT5 trading account.

    place(symbol, side, lots, sl, tp)      market order, magic WICKWALL_MAGIC, comment "WICKWALL"
    place_legs(symbol, side, lots, sl, targets)  one page order = 1-3 positions with the same stop, one per take-profit:
                                           1 TP: a single trade; 2: a TP1 trade + a runner; 3: TP1, TP2 and a runner
    place_pair(symbol, side, lots, ...)    the two-target order (TP1 trade + runner)
    split_lots / split_n                   how the lots are split between the trades
    set_sltp(ticket, sl, tp)               move stop and/or target freely (OrderManager.modify_sl only tightens)
    close(ticket, volume=None)             close all of a position, or part of it (rounded to the volume step)
    positions(symbols)                     open positions on those symbols, ours and the trader's own

Everything runs on the single MT5 thread (backend/mt5/executor.py), like the rest of the platform.
"""
from __future__ import annotations

import math
from typing import Any

from backend.mt5.executor import run_mt5
from backend.utils.logger import get_logger

logger = get_logger(__name__)
WICKWALL_MAGIC = 7_900_001

try:
    import MetaTrader5 as mt5
except ImportError:  # dev machines without the terminal
    mt5 = None


def _round_price(v: float, info) -> float:
    if not info:
        return float(v)
    ts = info.trade_tick_size or info.point
    return round(round(v / ts) * ts, info.digits) if ts else round(v, info.digits)


def _round_volume(v: float, info) -> float:
    step = (info.volume_step if info else 0.01) or 0.01
    vmin = (info.volume_min if info else 0.01) or 0.01
    vol = math.floor(v / step + 1e-9) * step
    return round(max(vol, 0.0), 8) if vol >= vmin - 1e-12 else 0.0


async def place(symbol: str, side: str, lots: float, sl: float, tp: float | None) -> dict[str, Any]:
    from backend.mt5.order_manager import OrderManager
    if mt5 is None:
        return {"success": False, "error": "MT5 is not available on this server"}
    reason = await run_mt5(OrderManager.entry_block_reason, symbol, side)
    if reason:
        return {"success": False, "error": reason}
    info = await run_mt5(mt5.symbol_info, symbol)
    vol = _round_volume(float(lots), info)
    if vol <= 0:
        return {"success": False, "error": f"{lots} lots is below the broker's minimum for {symbol}"}
    res = await OrderManager.place_market_order(symbol, side, vol, _round_price(sl, info),
                                                _round_price(tp, info) if tp else 0.0, WICKWALL_MAGIC,
                                                comment="WICKWALL")
    return res


LEG_COMMENT = {"tp1": "WICKWALL TP1", "tp2": "WICKWALL TP2", "runner": "WICKWALL RUN", None: "WICKWALL"}
COMMENT_LEG = {v: k for k, v in LEG_COMMENT.items()}
LEG_NAMES = {1: [None], 2: ["tp1", "runner"], 3: ["tp1", "tp2", "runner"]}


def split_weights(lots: float, weights: list[float], vmin: float = 0.01, step: float = 0.01) -> tuple[list[float], str | None]:
    """Lots per trade for a total split by weights (nearest target first). Each part is rounded down to the volume
    step; the last trade (the runner) takes what is left. A part below the broker's minimum is raised to the minimum
    (trade the minimum on each leg rather than skip one) and the note says the new total."""
    step = step or 0.01
    vmin = vmin or 0.01

    def down(v):
        return round(math.floor(v / step + 1e-9) * step, 8)

    tot_w = sum(weights) or 1.0
    parts = [down(float(lots) * w / tot_w) for w in weights[:-1]]
    parts.append(down(float(lots) - sum(parts)))
    raised = [max(p, vmin) for p in parts]
    note = None
    if raised != parts:
        note = (f"each trade at least the minimum {vmin:g} lots (total {round(sum(raised), 8):g})" if len(parts) > 1
                else f"raised to the minimum {vmin:g} lots")
    return raised, note


def split_n(lots: float, n: int, vmin: float = 0.01, step: float = 0.01) -> tuple[list[float], str | None]:
    """Equal split into n trades."""
    return split_weights(lots, [1.0] * max(1, int(n)), vmin, step)


def split_lots(lots: float, vmin: float = 0.01, step: float = 0.01) -> tuple[float, float, str | None]:
    """(TP1 lots, runner lots, note): two equal trades."""
    (a, b), note = split_weights(lots, [0.5, 0.5], vmin, step)
    return a, b, note


async def volume_limits(symbol: str) -> tuple[float, float]:
    if mt5 is None:
        return 0.01, 0.01
    try:
        info = await run_mt5(mt5.symbol_info, symbol)
        if info:
            return float(info.volume_min or 0.01), float(info.volume_step or 0.01)
    except Exception:
        pass
    return 0.01, 0.01


async def place_legs(symbol: str, side: str, lots: float | list[float], sl: float, targets: list[float | None]) -> dict[str, Any]:
    """1-3 market positions with the same stop, one per target (nearest first). The broker holds every target, so
    each is taken even if this server misses the moment. If a later trade fails after the first filled, the ones
    that filled stay open and the result says so."""
    if mt5 is None:
        return {"success": False, "error": "MT5 is not available on this server"}
    n = len(targets)
    if n not in LEG_NAMES:
        return {"success": False, "error": "1, 2 or 3 take-profits"}
    from backend.mt5.order_manager import OrderManager
    reason = await run_mt5(OrderManager.entry_block_reason, symbol, side)
    if reason:
        return {"success": False, "error": reason}
    info = await run_mt5(mt5.symbol_info, symbol)
    vmin, step = getattr(info, "volume_min", 0.01), getattr(info, "volume_step", 0.01)
    if isinstance(lots, list | tuple):          # lots per trade, as the trader allocated them
        if len(lots) != n:
            return {"success": False, "error": "one lot size per take-profit"}
        vols, note = [], None
        for v in lots:
            (x,), nt = split_weights(float(v), [1.0], vmin, step)
            vols.append(x)
            note = note or (f"a trade below the minimum was raised to {vmin:g} lots" if nt else None)
    else:
        vols, note = split_n(lots, n, vmin, step)
    legs = []
    for i, (leg, vol, tp) in enumerate(zip(LEG_NAMES[n], vols, targets)):
        res = await _place_one(symbol, side, vol, sl, tp, info, LEG_COMMENT[leg])
        legs.append({"leg": leg, "lots": vol, "tp": tp, **res})
        if i == 0 and not res.get("success"):
            return {"success": False, "error": res.get("error") or "order rejected", "legs": legs}
    out = {"success": True, "legs": legs, "notes": [note] if note else []}
    for x in legs[1:]:
        if not x.get("success"):
            out["notes"].append(f"the {x['leg'] or 'trade'} was NOT opened ({x.get('error')}); the others are open")
    return out


async def place_pair(symbol: str, side: str, lots: float, sl: float, tp1: float, tp2: float | None) -> dict[str, Any]:
    """Two positions with the same stop: one closes itself at TP1, the runner goes to the next zone."""
    return await place_legs(symbol, side, lots, sl, [tp1, tp2])


async def _place_one(symbol: str, side: str, vol: float, sl: float, tp: float | None, info, comment: str) -> dict:
    from backend.mt5.order_manager import OrderManager
    try:
        return await OrderManager.place_market_order(symbol, side, vol, _round_price(sl, info),
                                                     _round_price(tp, info) if tp else 0.0, WICKWALL_MAGIC,
                                                     comment=comment)
    except Exception as e:  # a failed send must not hide that the other leg filled
        logger.exception(f"[WICKWALL] {comment} order failed: {e}")
        return {"success": False, "error": str(e)}


async def set_sltp(ticket: int, sl: float | None, tp: float | None) -> dict[str, Any]:
    if mt5 is None:
        return {"success": False, "error": "MT5 is not available on this server"}
    pos = await run_mt5(mt5.positions_get, ticket=int(ticket))
    if not pos:
        return {"success": False, "error": "position not found"}
    p = pos[0]
    info = await run_mt5(mt5.symbol_info, p.symbol)
    req = {"action": int(mt5.TRADE_ACTION_SLTP), "position": int(ticket), "symbol": str(p.symbol),
           "sl": float(_round_price(sl, info)) if sl else float(p.sl),
           "tp": float(_round_price(tp, info)) if tp else float(p.tp), "magic": int(p.magic)}
    r = await run_mt5(mt5.order_send, req)
    if r is None:
        return {"success": False, "error": f"MT5 returned nothing: {await run_mt5(mt5.last_error)}"}
    if r.retcode != mt5.TRADE_RETCODE_DONE:
        return {"success": False, "error": r.comment or f"retcode {r.retcode}"}
    return {"success": True, "sl": req["sl"], "tp": req["tp"]}


async def close(ticket: int, volume: float | None = None, comment: str = "WICKWALL close") -> dict[str, Any]:
    if mt5 is None:
        return {"success": False, "error": "MT5 is not available on this server"}
    pos = await run_mt5(mt5.positions_get, ticket=int(ticket))
    if not pos:
        return {"success": False, "error": "position not found"}
    p = pos[0]
    info = await run_mt5(mt5.symbol_info, p.symbol)
    vol = float(p.volume) if not volume else _round_volume(min(float(volume), float(p.volume)), info)
    if vol <= 0:
        return {"success": False, "error": "that is below the broker's minimum lot"}
    buy = p.type == mt5.POSITION_TYPE_BUY
    tk = await run_mt5(mt5.symbol_info_tick, p.symbol)
    if not tk:
        return {"success": False, "error": "no price"}
    fill = mt5.ORDER_FILLING_FOK if info and (info.filling_mode & 1) else mt5.ORDER_FILLING_IOC
    req = {"action": int(mt5.TRADE_ACTION_DEAL), "symbol": str(p.symbol), "volume": float(vol),
           "type": int(mt5.ORDER_TYPE_SELL if buy else mt5.ORDER_TYPE_BUY), "position": int(ticket),
           "price": float(tk.bid if buy else tk.ask), "deviation": 20, "magic": int(p.magic),
           "comment": comment[:31], "type_time": int(mt5.ORDER_TIME_GTC), "type_filling": int(fill)}
    r = await run_mt5(mt5.order_send, req)
    if r is None or r.retcode != mt5.TRADE_RETCODE_DONE:
        return {"success": False, "error": (r.comment if r else str(await run_mt5(mt5.last_error)))}
    return {"success": True, "closed": vol, "remaining": round(float(p.volume) - vol, 8)}


async def platform_positions(symbols: set[str]) -> list[dict[str, Any]] | None:
    """The platform's own positions (magic WICKWALL_MAGIC) on any of `symbols`, in one terminal call. None when the
    terminal did not answer (an empty list means there are none)."""
    if mt5 is None or not symbols:
        return []
    try:
        ps = await run_mt5(mt5.positions_get)
    except Exception as e:
        logger.warning(f"[WICKWALL] positions_get failed: {e}")
        return None
    if ps is None:
        return None
    return [{"ticket": int(p.ticket), "symbol": p.symbol, "side": "BUY" if p.type == 0 else "SELL",
             "lots": float(p.volume), "entry": float(p.price_open), "sl": float(p.sl), "tp": float(p.tp),
             "price": float(p.price_current), "profit": float(p.profit), "magic": int(p.magic), "time": int(p.time),
             "comment": p.comment, "source": "platform"}
            for p in ps if int(p.magic) == WICKWALL_MAGIC and p.symbol in symbols]


async def positions(symbols: list[str]) -> list[dict[str, Any]]:
    if mt5 is None:
        return []
    out = []
    for sym in symbols:
        ps = await run_mt5(mt5.positions_get, symbol=sym) or []
        for p in ps:
            out.append({"ticket": int(p.ticket), "symbol": p.symbol, "side": "BUY" if p.type == 0 else "SELL",
                        "lots": float(p.volume), "entry": float(p.price_open), "sl": float(p.sl), "tp": float(p.tp),
                        "price": float(p.price_current), "profit": float(p.profit), "magic": int(p.magic),
                        "time": int(p.time), "comment": p.comment, "source": "platform" if p.magic == WICKWALL_MAGIC else "mt5"})
    return out
