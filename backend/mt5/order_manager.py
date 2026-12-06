"""
backend/mt5/order_manager.py

Order placement, modification, and multi-position management logic.
"""

import asyncio
import math
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from backend.utils.logger import get_logger
from backend.mt5.executor import mt5_executor

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None

logger = get_logger(__name__)

# Aliased to the process-wide single MT5 thread. This module used to own a
# separate pool, which meant MT5 was called from a thread that did not hold
# the terminal connection. See backend/mt5/executor.py.
_executor = mt5_executor

# MT5 retcodes that indicate a permanent, broker/account-side condition — retrying
# immediately will not help (the account/symbol needs to be fixed in the MT5 terminal
# or with the broker). Map each to a human-actionable hint for alerts/logs.
_PERMANENT_RETCODES: dict[int, str] = {
    10017: "Trade disabled — check that AutoTrading is enabled in the MT5 terminal and "
           "that this account/symbol has trading permissions with the broker.",
    10018: "Market closed for this symbol.",
    10019: "No money — insufficient margin/funds for this volume.",
    10027: "AutoTrading is disabled in the MT5 client terminal (toggle it on).",
    10031: "No connection to the trade server.",
    10032: "Trading is prohibited for this account (e.g. investor/read-only login).",
    10033: "Order limit for this account has been reached.",
    10034: "Volume limit for this account/symbol has been reached.",
}


# MT5 SYMBOL_TRADE_MODE_*: 0 disabled, 1 long only, 2 short only, 3 close only, 4 full.
_TRADE_MODE_BLOCKS = {
    0: "trading is DISABLED for this symbol at the broker",
    3: "the broker has this symbol in CLOSE-ONLY mode - no new positions can be opened "
       "(existing ones can still be closed)",
}


class OrderManager:
    """Handles execution of orders on MT5."""

    @staticmethod
    def entry_block_reason(symbol: str, direction: str) -> str | None:
        """Why the BROKER will not accept a new position on `symbol` in
        `direction` right now, or None. Read from the symbol's own trade mode.

        Deriv put Vol over Crash 550/750 in close-only mode (2026-10): without
        this check the bot sized and sent orders that came back as 10044 "Only
        position closing is allowed" on demo and, with no price published,
        "lot size below minimum" on live - neither of which said what was wrong.
        Call on the MT5 thread."""
        if not mt5:
            return None
        info = mt5.symbol_info(symbol)
        if info is None:
            return None
        mode = getattr(info, "trade_mode", 4)
        buy = str(direction).upper() in ("BUY", "BULLISH", "LONG")
        if mode in _TRADE_MODE_BLOCKS:
            return f"{symbol}: {_TRADE_MODE_BLOCKS[mode]}"
        if mode == 1 and not buy:
            return f"{symbol}: the broker allows LONG positions only"
        if mode == 2 and buy:
            return f"{symbol}: the broker allows SHORT positions only"
        return None

    @staticmethod
    async def place_market_order(
        symbol: str,
        direction: str,
        volume: float,
        sl: float,
        tp: float,
        magic: int,
        comment: str = "",
        deviation_points: int = 20,
        signal_entry_price: float | None = None,
    ) -> dict[str, Any]:
        """Place a single market order.

        deviation_points: [Task 1.9] max allowed slippage in MT5-native points —
        was a hardcoded 20 here; callers should pass
        config.risk.mt5_order_deviation_points. Default kept at 20 so any caller
        that doesn't pass it explicitly sees unchanged behaviour.

        signal_entry_price: [2.8/A5] the theoretical price sl/tp were computed
        relative to (the strategy's signal entry), if known. When supplied,
        sl/tp are re-anchored by the delta between this and the actual live
        fill (tick.ask/tick.bid) before submission — the same fix applied in
        backtester/engine.py::_create_position (2.7), for backtest/live
        parity. None (the default) skips re-anchoring for any caller that
        doesn't have this value (unchanged prior behaviour).
        """
        logger.info(f"Placing {direction} on {symbol} (vol: {volume})")
        
        if not mt5:
            logger.info("MOCK MODE: Order placed successfully.")
            return {"success": True, "ticket": 12345}

        # ── IPC Auto-Recovery ──
        terminal_info = mt5.terminal_info()
        if terminal_info is None or not terminal_info.connected:
            logger.warning("MT5 connection lost in OrderManager. Attempting to re-initialize IPC...")
            from backend.mt5.executor import reinitialize
            reinitialize(mt5)
            
        action = mt5.ORDER_TYPE_BUY if direction.upper() in ("BUY", "BULLISH") else mt5.ORDER_TYPE_SELL
        
        tick = mt5.symbol_info_tick(symbol)
        if not tick:
            logger.error(f"Order failed: Invalid symbol {symbol} or not found in Market Watch.")
            return {"success": False, "error": "Invalid symbol"}
            
        price = tick.ask if direction.upper() in ("BUY", "BULLISH") else tick.bid

        # [2.8/A5] Re-anchor SL/TP to the actual live fill, mirroring the
        # backtest fix (2.7): shift both by the same delta between the
        # theoretical signal entry and the real fill price, so realised risk
        # matches what was sized instead of drifting with execution slippage.
        if signal_entry_price is not None and signal_entry_price > 0:
            fill_delta = price - signal_entry_price
            if fill_delta != 0.0:
                if sl > 0:
                    sl = sl + fill_delta
                if tp > 0:
                    tp = tp + fill_delta

        sym_info = mt5.symbol_info(symbol)
        if not sym_info:
            logger.error(f"Order failed: Could not get symbol info for {symbol}")
            return {"success": False, "error": "Symbol info error"}
        blocked = OrderManager.entry_block_reason(symbol, direction)
        if blocked:
            logger.warning(f"Order refused before sending: {blocked}")
            return {"success": False, "error": blocked, "permanent": True}
            
        digits = sym_info.digits
        tick_size = sym_info.trade_tick_size
        
        # Round prices to the nearest valid tick step for the instrument
        if tick_size > 0:
            sl = round(round(sl / tick_size) * tick_size, digits) if sl > 0 else 0.0
            tp = round(round(tp / tick_size) * tick_size, digits) if tp > 0 else 0.0
        else:
            sl = round(sl, digits) if sl > 0 else 0.0
            tp = round(tp, digits) if tp > 0 else 0.0
        
        # [2.20/D9] Floor to the lot step — never round up (which can push an
        # already-at-the-margin-cap lot back above the cap it was just
        # clamped to) — and never clamp UP to volume_min: a volume that
        # floors below the broker's minimum is un-fillable at the intended
        # risk and must be a refusal, not a silent size-up.
        vol_step = sym_info.volume_step
        volume = min(volume, sym_info.volume_max)
        if vol_step > 0:
            volume = math.floor(volume / vol_step) * vol_step
        volume = round(volume, 8)  # Clean float artifacts
        if volume <= 0 or volume < sym_info.volume_min:
            err_msg = (
                f"Volume {volume} floors below {symbol}'s minimum tradeable "
                f"volume {sym_info.volume_min} — refusing rather than rounding up."
            )
            logger.warning(err_msg)
            return {"success": False, "error": err_msg}

        # Pre-execution validation to give clear error messages for stale signals (Invalid stops)
        stoplevel = sym_info.trade_stops_level * sym_info.point
        if direction.upper() in ("BUY", "BULLISH"):
            if sl > 0 and sl >= tick.bid - stoplevel:
                err_msg = (
                    f"Stale Signal (Slippage): SL ({sl}) is already hit or too close to current Bid ({tick.bid}). "
                    f"Stoplevel: {round(stoplevel, sym_info.digits)}"
                )
                logger.warning(err_msg)
                return {"success": False, "error": err_msg, "stale": True}
            if tp > 0 and tp <= tick.bid + stoplevel:
                err_msg = (
                    f"Stale Signal (Slippage): TP ({tp}) is already hit or too close to current Bid ({tick.bid}). "
                    f"Stoplevel: {round(stoplevel, sym_info.digits)}"
                )
                logger.warning(err_msg)
                return {"success": False, "error": err_msg, "stale": True}
        else:
            if sl > 0 and sl <= tick.ask + stoplevel:
                err_msg = (
                    f"Stale Signal (Slippage): SL ({sl}) is already hit or too close to current Ask ({tick.ask}). "
                    f"Stoplevel: {round(stoplevel, sym_info.digits)}"
                )
                logger.warning(err_msg)
                return {"success": False, "error": err_msg, "stale": True}
            if tp > 0 and tp >= tick.ask - stoplevel:
                err_msg = (
                    f"Stale Signal (Slippage): TP ({tp}) is already hit or too close to current Ask ({tick.ask}). "
                    f"Stoplevel: {round(stoplevel, sym_info.digits)}"
                )
                logger.warning(err_msg)
                return {"success": False, "error": err_msg, "stale": True}
        
        filling_type = mt5.ORDER_FILLING_FOK if (sym_info.filling_mode & 1) else mt5.ORDER_FILLING_IOC
        
        # Exact Python types, every field. Newer MetaTrader5 packages (the VPS
        # runs 5.0.6231) refuse a request with e.g. a float `deviation` (20.0
        # from a JSON-saved setting) or a numpy number, and they refuse it by
        # returning None - which looked exactly like a lost connection.
        request = {
            "action": int(mt5.TRADE_ACTION_DEAL),
            "symbol": str(symbol),
            "volume": float(volume),
            "type": int(action),
            "price": float(price),
            "sl": float(sl),
            "tp": float(tp),
            "deviation": int(round(float(deviation_points or 0))),
            "magic": int(magic),
            "comment": str(comment or "")[:31],
            "type_time": int(mt5.ORDER_TIME_GTC),
            "type_filling": int(filling_type),
        }

        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(
            _executor,
            lambda: mt5.order_send(request)
        )

        if result is None:
            # MT5 says WHY in last_error(); without it every refusal read as
            # "connection lost?" and could not be told apart.
            try:
                why = await loop.run_in_executor(_executor, mt5.last_error)
            except Exception as e:                      # noqa: BLE001
                why = f"last_error() unavailable: {e}"
            logger.error(f"Order failed: MT5 returned None - last_error={why} - request={request}")
            return {"success": False, "error": f"MT5 returned None: {why}"}

        # Phase-5 fix: fall back to ORDER_FILLING_RETURN once if the broker
        # rejects our bitmask-selected filling mode as unsupported (retcode
        # 10030 = TRADE_RETCODE_INVALID_FILL). Kept simple — one retry, no
        # further fallback chain.
        if result.retcode == 10030 and filling_type != mt5.ORDER_FILLING_RETURN:
            logger.warning(
                f"Order rejected: unsupported filling mode ({filling_type}) for {symbol} — "
                f"retrying once with ORDER_FILLING_RETURN."
            )
            retry_request = dict(request)
            retry_request["type_filling"] = int(mt5.ORDER_FILLING_RETURN)
            result = await loop.run_in_executor(
                _executor,
                lambda: mt5.order_send(retry_request)
            )
            if result is None:
                why = mt5.last_error()
                logger.error(f"Order failed: MT5 returned None on filling-mode retry - last_error={why}")
                return {"success": False, "error": f"MT5 returned None: {why}"}

        if result.retcode != mt5.TRADE_RETCODE_DONE:
            err = result.comment
            if result.retcode == 10016:
                err = f"Invalid stops | SL: {sl}, TP: {tp} | Ask: {tick.ask}, Bid: {tick.bid} | Stoplevel: {sym_info.trade_stops_level}"
            permanent_hint = _PERMANENT_RETCODES.get(result.retcode)
            if permanent_hint:
                err = f"{err} — {permanent_hint}"
                logger.error(f"Order failed: {result.retcode} - {err}")
                return {"success": False, "error": err, "permanent": True}
            logger.error(f"Order failed: {result.retcode} - {err}")
            return {"success": False, "error": err}

        return {"success": True, "ticket": result.order}

    @staticmethod
    async def place_multi_position_order(
        symbol: str,
        direction: str,
        volumes: list[float],
        sl: float,
        tps: list[float],
        magic_base: int,
        deviation_points: int = 20,
        signal_entry_price: float | None = None,
    ) -> list[dict[str, Any]]:
        """
        Place multiple sub-positions for TP1, TP2, TP3.

        signal_entry_price: [2.8/A5] passed through to each leg's
        place_market_order so every leg is re-anchored to the SAME actual
        fill (each leg gets its own live tick.ask/bid at send time, which can
        differ slightly between legs — re-anchoring relative to the shared
        theoretical signal entry keeps them consistent with how the sizing
        was computed).
        """
        logger.info(f"Placing multi-position on {symbol}")
        results = []

        for i, (vol, tp) in enumerate(zip(volumes, tps)):
            magic = magic_base + i
            comment = f"TP{i+1}"
            res = await OrderManager.place_market_order(
                symbol, direction, vol, sl, tp, magic, comment,
                deviation_points=deviation_points, signal_entry_price=signal_entry_price,
            )
            results.append(res)

        return results

    @staticmethod
    async def modify_sl(ticket: int, new_sl: float) -> bool:
        """Modify stop loss of an open position (used for BE and Trailing)."""
        logger.info(f"Modifying SL for {ticket} to {new_sl}")
        
        if not mt5:
            return True
            
        loop = asyncio.get_running_loop()
        position = await loop.run_in_executor(_executor, lambda: mt5.positions_get(ticket=ticket))
        if not position:
            return False
            
        pos = position[0]
        sym_info = mt5.symbol_info(pos.symbol)
        digits = sym_info.digits if sym_info else 5
        tick_size = sym_info.trade_tick_size if sym_info else 0.0
        point = sym_info.point if sym_info else 0.00001
        
        # Ensure SL respects minimum distance (stops level or spread)
        stops_level = sym_info.trade_stops_level if sym_info else 0
        spread = sym_info.spread if sym_info else 0
        min_distance = max(stops_level, spread, 2) * point

        tick = mt5.symbol_info_tick(pos.symbol)
        if tick:
            is_buy = pos.type == mt5.POSITION_TYPE_BUY
            if is_buy:
                max_sl = tick.bid - min_distance
                if new_sl > max_sl:
                    logger.info(
                        f"SL {new_sl:.5f} too close to bid {tick.bid:.5f} "
                        f"(stops_level={stops_level}, min_distance={min_distance:.5f}) "
                        f"for BUY {ticket} — adjusting to {max_sl:.5f}"
                    )
                    new_sl = max_sl
            else:
                min_sl = tick.ask + min_distance
                if new_sl < min_sl:
                    logger.info(
                        f"SL {new_sl:.5f} too close to ask {tick.ask:.5f} "
                        f"(stops_level={stops_level}, min_distance={min_distance:.5f}) "
                        f"for SELL {ticket} — adjusting to {min_sl:.5f}"
                    )
                    new_sl = min_sl

        # Skip if new_sl is not better than current SL
        if pos.sl != 0.0:
            is_buy = pos.type == mt5.POSITION_TYPE_BUY
            if (is_buy and new_sl <= pos.sl) or (not is_buy and new_sl >= pos.sl):
                logger.info(f"Skipping SL modification for {ticket}: adjusted SL {new_sl} is not better than current SL {pos.sl}")
                return True

        if tick_size > 0:
            rounded_sl = round(round(new_sl / tick_size) * tick_size, digits)
        else:
            rounded_sl = round(new_sl, digits)

        if rounded_sl == pos.sl:
            return True

        # Exact Python types - see place_market_order.
        request = {
            "action": int(mt5.TRADE_ACTION_SLTP),
            "position": int(ticket),
            "symbol": str(pos.symbol),
            "sl": float(rounded_sl),
            "tp": float(pos.tp),
            "magic": int(pos.magic),
        }

        result = await loop.run_in_executor(
            _executor,
            lambda: mt5.order_send(request)
        )

        if result is None:
            logger.error(f"Modify SL failed: MT5 returned None - last_error={mt5.last_error()} - request={request}")
            return False

        if result.retcode != mt5.TRADE_RETCODE_DONE:
            # "Invalid stops" = price moved too fast, SL now too close — not a system error
            if "invalid stops" in (result.comment or "").lower():
                logger.info(
                    f"SL modify skipped for {ticket}: {result.comment} "
                    f"(requested={rounded_sl:.5f}, current_sl={pos.sl:.5f}) — price not far enough from entry yet"
                )
                return True  # Not an error — will retry next tick
            logger.error(f"Modify SL failed: {result.comment} (ticket={ticket}, sl={rounded_sl})")
            return False

        return True

    @staticmethod
    async def close_position(ticket: int, deviation_points: int = 20, comment: str = "manual close") -> bool:
        """Close an open position at market. `comment` is stamped on the closing deal."""
        logger.info(f"Closing position {ticket}")
        
        if not mt5:
            return True
            
        loop = asyncio.get_running_loop()
        position = await loop.run_in_executor(_executor, lambda: mt5.positions_get(ticket=ticket))
        if not position:
            logger.error(f"Position {ticket} not found")
            return False
            
        position = position[0]
        symbol = position.symbol
        # Phase-5 fix: position.type is a POSITION_TYPE_* value (0=BUY, 1=SELL),
        # not an ORDER_TYPE_* value — comparing against mt5.ORDER_TYPE_BUY only
        # "worked" because the two enums happen to share the same integer value
        # today; fragile to a future MT5 SDK change. Compare against the correct
        # POSITION_TYPE_BUY constant instead.
        direction = "SELL" if position.type == mt5.POSITION_TYPE_BUY else "BUY" # opposite to close
        action = mt5.ORDER_TYPE_SELL if direction == "SELL" else mt5.ORDER_TYPE_BUY
        
        tick = await loop.run_in_executor(_executor, lambda: mt5.symbol_info_tick(symbol))
        if not tick:
            logger.error(f"Close failed: Invalid symbol {symbol} or not found in Market Watch.")
            return False
            
        price = tick.bid if action == mt5.ORDER_TYPE_SELL else tick.ask
        
        sym_info = await loop.run_in_executor(_executor, lambda: mt5.symbol_info(symbol))
        filling_type = mt5.ORDER_FILLING_FOK if sym_info and (sym_info.filling_mode & 1) else mt5.ORDER_FILLING_IOC
        
        # Exact Python types - see place_market_order.
        request = {
            "action": int(mt5.TRADE_ACTION_DEAL),
            "symbol": str(symbol),
            "volume": float(position.volume),
            "type": int(action),
            "position": int(ticket),
            "price": float(price),
            "deviation": int(round(float(deviation_points or 0))),
            "magic": int(position.magic),
            "comment": str(comment or "manual close")[:31],
            "type_time": int(mt5.ORDER_TIME_GTC),
            "type_filling": int(filling_type),
        }
        
        result = await loop.run_in_executor(
            _executor, 
            lambda: mt5.order_send(request)
        )
        if result is None:
            logger.error(f"Close position {ticket} failed: MT5 returned None - "
                         f"last_error={mt5.last_error()} - request={request}")
            return False
            
        return result.retcode == mt5.TRADE_RETCODE_DONE

    @staticmethod
    async def get_closed_positions_since(
        last_check_time: float,
        bot_only: bool = False,
        known_tickets: set | None = None,
        magic_base: int | None = None,
    ) -> list[dict[str, Any]]:
        """Get positions closed since last_check_time.

        `magic` is now included on every returned deal, because the caller has
        to be able to tell a trade the bot placed from one it did not. Passing
        `bot_only=True` applies that filter here (see
        backend/services/trade_ownership.py): every other deal in the account's
        history - manual trades, another EA's trades, the months of history
        that were already on the account before the bot ever logged in - is
        dropped, so it can never reach the P&L accumulator or the circuit
        breaker's drawdown counters.
        """
        if not mt5:
            return []

        from datetime import datetime, timedelta

        loop = asyncio.get_running_loop()
        now = datetime.now() + timedelta(days=1)
        start_dt = datetime.fromtimestamp(last_check_time)

        deals = await loop.run_in_executor(
            _executor,
            lambda: mt5.history_deals_get(start_dt, now)
        )

        if not deals:
            return []

        from backend.services.trade_ownership import is_bot_deal

        closed_deals = []
        for d in deals:
            if d.entry == mt5.DEAL_ENTRY_OUT:
                if bot_only and not is_bot_deal(d, known_tickets, magic_base):
                    continue
                closed_deals.append({
                    "ticket": d.ticket,
                    "position_id": d.position_id,
                    "symbol": d.symbol,
                    "profit": d.profit,
                    "commission": d.commission,
                    "swap": d.swap,
                    "time": d.time,
                    "price": d.price,
                    "reason": getattr(d, 'reason', -1),
                    "magic": getattr(d, 'magic', 0),
                    "volume": getattr(d, 'volume', 0.0),
                    "deal_type": getattr(d, 'type', -1),
                })
        return closed_deals

    @staticmethod
    async def get_balance_operations_since(last_check_time: float) -> list[dict[str, Any]]:
        """Get deposits, withdrawals, and other balance operations."""
        if not mt5:
            return []
            
        from datetime import datetime
        
        loop = asyncio.get_running_loop()
        now = datetime.now()
        start_dt = datetime.fromtimestamp(last_check_time)
        
        deals = await loop.run_in_executor(
            _executor,
            lambda: mt5.history_deals_get(start_dt, now)
        )
        
        if not deals:
            return []
            
        operations = []
        for d in deals:
            # 2=BALANCE, 3=CREDIT, 4=CHARGE, 5=CORRECTION, 6=BONUS, 7=COMMISSION
            if getattr(d, 'type', 0) >= 2:
                operations.append({
                    "ticket": getattr(d, 'ticket', 0),
                    "type": getattr(d, 'type', 2),
                    "profit": getattr(d, 'profit', 0.0), # For deposits this is positive, withdrawals negative
                    "comment": getattr(d, 'comment', ''),
                    "time": getattr(d, 'time', 0)
                })
        return operations
