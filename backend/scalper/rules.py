"""Scalping Bot settings.

Defaults are the best always-on grid of the Dec 2026 research on Deriv's XAUUSD ticks (scripts/r2026_grid_*.py,
"AlgoEdge Always-on Grid Research.pdf"): 20 flat levels of 0.01, spacing 1 x A and trailing stop 4 x A where
A = $1.68 (gold's median 1-minute range), the side that was taken out re-laid at the new price ("re-open side"),
New York hours 12-21 UTC. Distances are in the instrument's own price ($ on gold, points on US Tech 100).
"""
from __future__ import annotations

from typing import Any

DEFAULT_RULES: dict[str, Any] = {
    "symbol": "XAUUSD",
    "live": False,                  # False = paper: the same rules on the live prices, nothing sent to MT5
    "mode": "reopen",               # reopen: only the side that was taken out is re-laid at the new price, the other
                                    #   side's orders stay (both sides always have orders: the research's winner)
                                    # both: when a side is re-laid, the other side's unfilled grid moves with it
    "levels": 20,                   # stop orders on EACH side
    "lot": 0.01,                    # every level (flat)
    "step": 1.68,                   # distance between levels
    "first_offset": 2.02,           # distance from the price to the first level on each side
    "initial_sl": 6.72,             # every order's stop from the moment it fills
    "trail_distance": 6.72,         # the stop trails this far behind the best price
    "trail_start": 0.0,             # start trailing once this far in profit
    "trail_step": 0.17,             # move the stop only when it improves by at least this much
    "cooldown_s": 0,                # wait this long after a side is flat before re-laying it
    "session_start_utc": 12,        # new grids only between these hours (UTC); outside them the orders already
    "session_end_utc": 21,          #   working stay, nothing new is laid (start == end: all day)
    "max_spread": 0.5,              # no new orders while the spread is wider than this
    "daily_loss_pct": 20.0,         # stop for the day (close everything) once today's result (open positions
                                    #   included) is this % of the
                                    #   balance at the start of the day (0 = off)
    "min_balance": 50.0,            # live: no new orders below this balance
    "pause_on_hand_close": False,   # True: a position closed by hand (MT5 or the page's close buttons) pauses the bot
                                    #   until Resume. False: that side is simply laid again, like any other close
    "news_before_min": 5,           # when News Trading is off: stand aside from this long before every high-impact
    "news_after_min": 30,           #   USD release to this long after it (when it is on, its own schedule decides)
    "paper_balance": 500.0,         # the paper book's starting balance
    "contract": 100.0,              # paper: money per 1.0 price move per lot (100 on gold); live uses the broker's
    "notify": True,                 # Telegram: state changes (news, session, limits, errors) and a summary
    "notify_summary_min": 60,       # summary of the closes every this many minutes (0 = no summaries)
}

MODES = ("reopen", "both")


def merge(saved: dict | None) -> dict:
    out = dict(DEFAULT_RULES)
    for k, v in (saved or {}).items():
        if k in DEFAULT_RULES and v is not None:
            out[k] = v
    return out


def validate(r: dict) -> list[str]:
    e = []
    if r["mode"] not in MODES:
        e.append(f"mode must be one of {', '.join(MODES)}")
    if not 1 <= int(r["levels"]) <= 40:
        e.append("levels must be 1-40 per side")
    for k in ("lot", "step", "first_offset", "initial_sl", "trail_distance"):
        if float(r[k]) <= 0:
            e.append(f"{k} must be above 0")
    for k in ("trail_start", "trail_step", "cooldown_s", "max_spread", "min_balance", "news_before_min",
              "news_after_min", "notify_summary_min"):
        if float(r[k]) < 0:
            e.append(f"{k} cannot be negative")
    for k in ("session_start_utc", "session_end_utc"):
        if not 0 <= int(r[k]) <= 24:
            e.append(f"{k} must be 0-24")
    if not 0 <= float(r["daily_loss_pct"]) <= 100:
        e.append("daily_loss_pct must be 0-100 (0 = off)")
    if float(r["paper_balance"]) <= 0:
        e.append("paper_balance must be above 0")
    if not str(r.get("symbol") or "").strip():
        e.append("symbol is needed")
    return e


def in_session(r: dict, hour: int) -> bool:
    a, b = int(r["session_start_utc"]) % 24, int(r["session_end_utc"]) % 24
    if a == b:
        return True
    return a <= hour < b if a < b else (hour >= a or hour < b)


def grid(r: dict, mid: float, side: str) -> list[float]:
    """Prices of one side's stop orders, nearest first."""
    off, step = float(r["first_offset"]), float(r["step"])
    n = int(r["levels"])
    return [mid + off + i * step if side == "B" else mid - off - i * step for i in range(n)]
