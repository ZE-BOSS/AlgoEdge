"""
backend/services/bot_resume.py - the strategy bot comes back after a restart if it was running before.

A deploy or a crash restarts the API, and the bot's scan loop lives in that process, so without this a restart
leaves the bot stopped until someone presses Start (12 Dec 2026: both bots stayed off for a day after a deploy).

    save(running, user_id, symbols, scan_interval)   on every Start and Stop (bot_service)
    resume_later()                                   at startup: if the last saved state was "running", start the
                                                     bot again with the same symbols once MT5 answers

Only a Start or Stop changes the saved state; a shutdown does not, so the bot resumes after a restart and stays
off after a deliberate Stop.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, Column, DateTime, Integer, String

from backend.data.database import Base
from backend.utils.logger import get_logger

logger = get_logger(__name__)
ROW_ID = 1
WAIT_FIRST_S = 20
TRY_FOR_S = 600


class BotRunState(Base):
    __tablename__ = "bot_run_state"
    id = Column(Integer, primary_key=True)
    running = Column(Boolean, default=False)
    user_id = Column(String(36), nullable=True)
    symbols = Column(JSON, default=list)
    scan_interval = Column(Integer, default=60)
    updated_at = Column(DateTime(timezone=True), nullable=True)


async def save(running: bool, user_id: str | None = None, symbols: list[str] | None = None,
               scan_interval: int | None = None) -> None:
    try:
        from backend.data.database import async_session
        async with async_session() as s:
            row = await s.get(BotRunState, ROW_ID)
            if row is None:
                row = BotRunState(id=ROW_ID)
                s.add(row)
            row.running = bool(running)
            if running:
                row.user_id, row.symbols, row.scan_interval = user_id, list(symbols or []), int(scan_interval or 60)
            row.updated_at = datetime.now(timezone.utc)
            await s.commit()
    except Exception as e:  # noqa: BLE001  the bot must start/stop even if this bookkeeping fails
        logger.warning(f"[BOT] could not save the run state: {e}")


async def load() -> dict | None:
    from backend.data.database import async_session
    async with async_session() as s:
        row = await s.get(BotRunState, ROW_ID)
        if row is None:
            return None
        return {"running": bool(row.running), "user_id": row.user_id, "symbols": list(row.symbols or []),
                "scan_interval": int(row.scan_interval or 60)}


async def _mt5_ready() -> bool:
    try:
        import MetaTrader5 as mt5

        from backend.mt5.executor import run_mt5
        return bool(await run_mt5(mt5.terminal_info))
    except Exception:  # noqa: BLE001
        return False


async def resume_later() -> None:
    """Start the bot again if it was running when the server went down. Waits for MT5, for up to 10 minutes."""
    try:
        st = await load()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[BOT] could not read the run state: {e}")
        return
    if not st or not st["running"] or not st["user_id"] or not st["symbols"]:
        return
    from backend.services.bot_service import bot_service
    await asyncio.sleep(WAIT_FIRST_S)
    waited = WAIT_FIRST_S
    while not await _mt5_ready():
        if waited >= TRY_FOR_S:
            msg = "Bot NOT resumed after the restart: MT5 did not answer for 10 minutes. Press Start when it is back."
            bot_service.log_system_event(msg, level="ERROR", category="BOT")
            await _tell(msg)
            return
        await asyncio.sleep(15)
        waited += 15
    if bot_service.running:
        return
    try:
        await bot_service.start(user_id=st["user_id"], symbols=st["symbols"], scan_interval=st["scan_interval"])
        msg = f"Bot resumed after a server restart: scanning {', '.join(st['symbols'])}."
        bot_service.log_system_event(msg, category="BOT")
        await _tell(msg)
    except Exception as e:  # noqa: BLE001
        msg = f"Bot NOT resumed after the restart: {e}. Press Start on the dashboard."
        bot_service.log_system_event(msg, level="ERROR", category="BOT")
        await _tell(msg)


async def _tell(text: str) -> None:
    try:
        from backend.services.telegram import telegram_service
        if telegram_service.configured:
            from backend.wickwall.engine import server_name
            name = server_name()
            await telegram_service.send_message(f"*{name or 'AlgoEdge'}*: {text}" if name else text)
    except Exception as e:  # noqa: BLE001
        logger.debug(f"[BOT] resume message not sent: {e}")
