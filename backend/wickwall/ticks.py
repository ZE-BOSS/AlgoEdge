"""
backend/wickwall/ticks.py - live prices for the Manual Trading chart, tick by tick.

The page opens one WebSocket per chart (GET /api/wickwall/ticks?symbol=..&token=..) and gets every price change,
like the MT5 chart: {"bid", "ask", "time", "t"}. `t` is the moment of the tick on the chart's own clock (the bars'
time convention), so the page can tell which candle the tick belongs to without guessing time zones.

Every open chart reads the same cached quote (at most one MT5 call per symbol per POLL_S), so a second tab or the
phone does not double the load on the single MT5 thread.
"""
from __future__ import annotations

import asyncio
import time

from backend.utils.logger import get_logger
from backend.wickwall import live as L

logger = get_logger(__name__)

POLL_S = 0.2              # how often a symbol is read from MT5 while a chart is open
HEARTBEAT_S = 5.0         # a message at least this often, so the page knows the line is alive
OFFSET_TTL_S = 300.0

_quotes: dict[str, tuple[float, dict | None]] = {}
_locks: dict[str, asyncio.Lock] = {}
_offsets: dict[str, tuple[float, int]] = {}


async def quote(symbol: str) -> dict | None:
    """The latest tick, read from MT5 at most once per POLL_S whoever asks."""
    now = time.monotonic()
    hit = _quotes.get(symbol)
    if hit and now - hit[0] < POLL_S:
        return hit[1]
    lock = _locks.setdefault(symbol, asyncio.Lock())
    async with lock:
        hit = _quotes.get(symbol)
        if hit and time.monotonic() - hit[0] < POLL_S:
            return hit[1]
        tk = await L.tick(symbol)
        _quotes[symbol] = (time.monotonic(), tk)
        return tk


def offset_from_bar(last_bar_time: int, now: float, period: int = 300) -> int | None:
    """Seconds between the bars' clock and UTC, from the forming bar: a forming 5m bar starts 0-5 minutes before
    now on its own clock, so the difference rounds to the clock's offset (to the half hour). None when the last bar
    is not the forming one (market closed, feed stalled)."""
    d = last_bar_time - now                    # (-period, 0] + offset
    off = round((d + period / 2) / 1800) * 1800
    if abs(d - off) > period + 60 or abs(off) > 14 * 3600:     # no time zone is further than 14 h from UTC
        return None
    return int(off)


async def bars_offset(symbol: str) -> int:
    """The chart's clock minus UTC (0 when the bars are in UTC; the broker's offset when they are server time)."""
    hit = _offsets.get(symbol)
    if hit and time.monotonic() - hit[0] < OFFSET_TTL_S:
        return hit[1]
    off = 0
    try:
        from backend.mt5.data_fetcher import DataFetcher
        df = await DataFetcher.get_historical_data(symbol, "M5", count=3)
        if len(df):
            got = offset_from_bar(int(df.time.values[-1]) if hasattr(df, "time") else int(df.index[-1].timestamp()),
                                  time.time())
            if got is not None:
                off = got
            elif hit:
                off = hit[1]
    except Exception as e:
        logger.debug(f"[WICKWALL] tick clock for {symbol}: {e}")
        if hit:
            off = hit[1]
    _offsets[symbol] = (time.monotonic(), off)
    return off


async def stream(ws, symbol: str) -> None:
    """Send every price change on `symbol` until the page goes away."""
    last = None
    sent = 0.0
    off = await bars_offset(symbol)
    off_at = time.monotonic()
    while True:
        if time.monotonic() - off_at > OFFSET_TTL_S:
            off, off_at = await bars_offset(symbol), time.monotonic()
        tk = await quote(symbol)
        now = time.monotonic()
        key = (tk["bid"], tk["ask"]) if tk else None
        if key != last or now - sent >= HEARTBEAT_S:
            msg = {"type": "tick", "symbol": symbol, "t": int(time.time()) + off, "offset": off}
            if tk:
                msg.update(bid=tk["bid"], ask=tk["ask"], time=tk["time"])
            await ws.send_json(msg)
            last, sent = key, now
        await asyncio.sleep(POLL_S)
