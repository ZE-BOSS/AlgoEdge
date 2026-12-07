"""
backend/news/terminal.py - the news trading MT5 terminal.

News trading never touches the instance's main MT5 account. Each instance (demo, live) has a second MT5 terminal in
its own Wine prefix with its own bridge (deploy/linux/add_terminal.sh demo-news / live-news), named in the
instance's .env:

    NEWS_MT5_BRIDGE=127.0.0.1:18821
    NEWS_MT5_BRIDGE_KEY_FILE=/opt/algoedge/demo-news/bridge.key

Calls run on this module's own single thread, so a slow news call never queues behind the main bot's MT5 work and
the bot never waits for the news loop. Without NEWS_MT5_BRIDGE news trading reports "no news terminal" and does
nothing.
"""
from __future__ import annotations

import asyncio
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from backend.utils.logger import get_logger

logger = get_logger(__name__)

_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="news-mt5")
_mt5: Any = None
_init_ok = False
_last_init = 0.0


def configured() -> bool:
    return bool(os.environ.get("NEWS_MT5_BRIDGE"))


def _client():
    """The BridgedMT5 for the news terminal (not installed as the MetaTrader5 module - the main bot owns that)."""
    global _mt5
    if _mt5 is not None:
        return _mt5
    spec = os.environ.get("NEWS_MT5_BRIDGE", "")
    if not spec:
        return None
    from backend.mt5.bridge_client import BridgedMT5

    host, _, port = spec.rpartition(":")
    kf = os.environ.get("NEWS_MT5_BRIDGE_KEY_FILE", "")
    key = os.environ.get("NEWS_MT5_BRIDGE_KEY", "").encode() or (Path(kf).read_bytes().strip() if kf else b"")
    if not key:
        logger.error("[NEWS] NEWS_MT5_BRIDGE is set but no key (NEWS_MT5_BRIDGE_KEY_FILE)")
        return None
    _mt5 = BridgedMT5((host or "127.0.0.1", int(port)), key, 20.0)
    return _mt5


def _ensure(mt5) -> bool:
    global _init_ok, _last_init
    if _init_ok:
        return True
    if time.monotonic() - _last_init < 10:
        return False
    _last_init = time.monotonic()
    try:
        # pinned to the news terminal's own install (its Wine prefix holds only that one)
        _init_ok = bool(mt5.initialize(path=os.environ.get("NEWS_MT5_TERMINAL", r"C:\Program Files\MetaTrader 5\terminal64.exe")))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[NEWS] news terminal initialize failed: {e}")
        _init_ok = False
    return _init_ok


async def call(fn_name: str, *args, **kwargs) -> Any:
    """mt5.<fn_name>(*args) on the news terminal, on the news thread. None when the terminal is unavailable."""
    mt5 = _client()
    if mt5 is None:
        return None

    def go():
        global _init_ok
        if not _ensure(mt5):
            return None
        try:
            return getattr(mt5, fn_name)(*args, **kwargs)
        except ConnectionError as e:
            _init_ok = False
            logger.warning(f"[NEWS] {fn_name}: {e}")
            return None
    return await asyncio.get_running_loop().run_in_executor(_executor, go)


async def run(fn: Callable[[Any], Any]) -> Any:
    """fn(mt5) on the news thread - for a few calls that must happen back to back."""
    mt5 = _client()
    if mt5 is None:
        return None

    def go():
        if not _ensure(mt5):
            return None
        return fn(mt5)
    return await asyncio.get_running_loop().run_in_executor(_executor, go)


def const(name: str, default: int = 0) -> int:
    mt5 = _client()
    return int(getattr(mt5, name, default)) if mt5 is not None else default


async def status() -> dict:
    if not configured():
        return {"configured": False, "connected": False,
                "message": "No news terminal on this server (NEWS_MT5_BRIDGE is not set). See deploy/linux/add_terminal.sh."}
    acc = await call("account_info")
    term = await call("terminal_info")
    if acc is None:
        return {"configured": True, "connected": False,
                "message": "The news terminal is not answering or not logged in to an account yet."}
    return {"configured": True, "connected": bool(term and getattr(term, "connected", False)),
            "login": int(acc.login), "server": str(acc.server), "name": str(getattr(acc, "name", "")),
            "currency": str(acc.currency), "balance": float(acc.balance), "equity": float(acc.equity),
            "margin_free": float(acc.margin_free), "leverage": int(acc.leverage),
            "trade_allowed": bool(getattr(term, "trade_allowed", False)) if term else False,
            "demo": int(getattr(acc, "trade_mode", 0)) == 0}
