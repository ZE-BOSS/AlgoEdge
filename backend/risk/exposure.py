"""
backend/risk/exposure.py - the account's open risk per instrument, from MT5 itself (live only).

Counts every position and pending order on the instrument, whoever placed it: the strategy bot, the copy-trader,
or the user by hand. Risk = the money lost if each stop is hit (a stop past the entry, i.e. locked profit, counts
0; a position or order without a stop is reported but cannot be priced). Both the strategy bot and the copier ask
`room_for` before placing anything, so several sources on one instrument can no longer stack past the cap
(Settings -> Risk -> max_symbol_open_risk_pct).
"""
from __future__ import annotations

import json
from typing import Any

from backend.utils.logger import get_logger

logger = get_logger(__name__)

BUY_TYPES = {0, 2, 4, 6}        # position BUY, BUY_LIMIT, BUY_STOP, BUY_STOP_LIMIT
SELL_TYPES = {1, 3, 5, 7}


def _loss_to_stop(side_buy: bool, price: float, sl: float, volume: float, tick_value: float, tick_size: float) -> float:
    if not sl or not price or tick_size <= 0:
        return 0.0
    move = (price - sl) if side_buy else (sl - price)
    return max(0.0, move / tick_size * tick_value * volume)


def risk_of(items: list[Any], tick_value: float, tick_size: float) -> tuple[float, int]:
    """(money at risk, how many have no stop) for MT5 positions/orders of one symbol."""
    total, no_sl = 0.0, 0
    for x in items or []:
        t = int(getattr(x, "type", -1))
        if t not in BUY_TYPES and t not in SELL_TYPES:
            continue
        price = float(getattr(x, "price_open", 0) or 0)
        vol = float(getattr(x, "volume", None) or getattr(x, "volume_current", 0) or 0)
        sl = float(getattr(x, "sl", 0) or 0)
        if not sl:
            no_sl += 1
            continue
        total += _loss_to_stop(t in BUY_TYPES, price, sl, vol, tick_value, tick_size)
    return total, no_sl


async def symbol_open_risk(symbol: str) -> tuple[float, int]:
    import MetaTrader5 as mt5
    from backend.mt5.executor import run_mt5

    info = await run_mt5(mt5.symbol_info, symbol)
    tv = float(getattr(info, "trade_tick_value", 0) or 0)
    ts = float(getattr(info, "trade_tick_size", 0) or 0)
    pos = await run_mt5(mt5.positions_get, symbol=symbol) or ()
    ords = await run_mt5(mt5.orders_get, symbol=symbol) or ()
    r1, n1 = risk_of(list(pos), tv, ts)
    r2, n2 = risk_of(list(ords), tv, ts)
    return r1 + r2, n1 + n2


def check_room(open_risk: float, new_risk: float, balance: float, cap_pct: float, symbol: str) -> tuple[bool, str]:
    """Pure: may `new_risk` be added to `open_risk` on `symbol` under `cap_pct` % of `balance`?"""
    if cap_pct <= 0 or balance <= 0:
        return True, ""
    after = (open_risk + max(0.0, new_risk)) / balance * 100.0
    if after > cap_pct + 1e-9:
        return False, (f"{symbol}: open risk {open_risk / balance * 100:.1f}% + this trade {new_risk / balance * 100:.1f}% "
                       f"= {after:.1f}% would pass the {cap_pct:g}% per-instrument cap (strategies + copy trading)")
    return True, ""


async def room_for(symbol: str, new_risk: float, balance: float, cap_pct: float) -> tuple[bool, str]:
    """Live check before placing. Fails open (allows) if MT5 cannot be read - the bot's own caps still apply."""
    if cap_pct <= 0:
        return True, ""
    try:
        open_risk, no_sl = await symbol_open_risk(symbol)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[EXPOSURE] {symbol}: could not read open risk ({e}) - cap not applied to this trade")
        return True, ""
    ok, why = check_room(open_risk, new_risk, balance, cap_pct, symbol)
    if not ok:
        logger.info(f"[EXPOSURE] {why}" + (f" ({no_sl} open without a stop not counted)" if no_sl else ""))
    return ok, why


def effective_cap(symbol_cap: float | None, hard_cap: float | None, default: float) -> float:
    """The per-instrument cap actually applied: Settings -> Risk max_symbol_open_risk_pct (its default if never
    saved), but never below the max_risk_hard_cap_pct the user set (11 Dec 2026: hard cap 12%, the instrument cap
    was left at its 10% default, and a 10.4% single signal on a flat XAUUSD was refused). 0 in the symbol cap = off."""
    sc = float(default if symbol_cap is None else symbol_cap)
    if sc <= 0:
        return 0.0
    hc = float(hard_cap or 0)
    return max(sc, hc)


async def user_symbol_cap(user_id: str) -> float:
    """The per-instrument cap for this user (see effective_cap)."""
    from sqlalchemy import select

    from backend.core.config_schema import RiskParams
    from backend.data.database import async_session
    from backend.data.models import UserConfigModel

    default = float(RiskParams.max_symbol_open_risk_pct)
    try:
        async with async_session() as s:
            row = (await s.execute(select(UserConfigModel).where(UserConfigModel.user_id == user_id))).scalars().first()
        if row and row.config_json:
            risk = json.loads(row.config_json).get("risk") or {}
            return effective_cap(risk.get("max_symbol_open_risk_pct"), risk.get("max_risk_hard_cap_pct"), default)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[EXPOSURE] could not read the per-instrument cap ({e}) - using {default}%")
    return default


def room_left(open_risk: float, balance: float, cap_pct: float) -> float:
    """Money that can still be risked on the instrument under the cap."""
    if cap_pct <= 0 or balance <= 0:
        return float("inf")
    return max(0.0, balance * cap_pct / 100.0 - max(0.0, open_risk))
