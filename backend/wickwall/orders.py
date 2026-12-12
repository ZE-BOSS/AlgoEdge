"""
backend/wickwall/orders.py - order actions for the Manual Trading page, on the instance's MT5 trading account.

    place(symbol, side, lots, sl, tp)      market order, magic WICKWALL_MAGIC, comment "WICKWALL"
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
