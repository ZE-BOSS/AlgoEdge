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
    "relay_hours": 0.0,             # every this many hours (on the UTC clock: 24 = at midnight) a side that holds no
                                    #   position has its unfilled grid laid again at the price (0 = never). On a 24/7
                                    #   index the unfilled grid can be left far behind the price and the bot stops
                                    #   trading for weeks; this keeps it trading (Dec 2026 tick study)
    "news_aside": "auto",           # stand aside around high-impact USD news: auto = yes for gold/FX/stock indices,
                                    #   no for Deriv synthetic indices (US news does not move them); on; off.
                                    #   While News Trading trades a release on the same account it always stands aside
}

MODES = ("reopen", "both")
NEWS_ASIDE = ("auto", "on", "off")

# Deriv synthetic indices: generated prices, open 24/7 (weekends too), not moved by economic news.
_SYNTH = ("VOLATILITY", "CRASH", "BOOM", "STEP", "JUMP", "RANGE BREAK", "DEX ", "DRIFT SWITCH", "MULTI STEP",
          "SKEW STEP", "TREK", "SPIKE", "HYBRID", "TACTICAL")


def is_synthetic(symbol: str) -> bool:
    s = (symbol or "").upper()
    return any(k in s for k in _SYNTH)


def calendar_aside(r: dict) -> bool:
    """Whether the scalper stands aside around the USD news calendar (when News Trading is off)."""
    v = str(r.get("news_aside") or "auto")
    if v == "on":
        return True
    if v == "off":
        return False
    return not is_synthetic(str(r.get("symbol") or ""))


# Tested setups to load on the page. Synthetics: the Dec 2026 tick study (every tick 1 Jan-18 Dec 2026 on Deriv MT5,
# 96 settings per index, research/r2612/scalp_ticks_run.py, "AlgoEdge Scalping Bot on Synthetics - 2026 Tick Test.pdf"):
# the four indices that passed every check, at Deriv's minimum lot. Distances in index points; contract 1 on all four.
_SYN_COMMON = {"live": False, "trail_start": 0.0, "cooldown_s": 0, "session_start_utc": 0, "session_end_utc": 0,
               "daily_loss_pct": 20.0, "news_aside": "auto", "contract": 1.0}
PRESETS: dict[str, dict[str, Any]] = {
    "gold": {"label": "Gold (XAUUSD) - Dec 2026 grid research",
             "note": "20 levels of 0.01, $1.68 apart, $6.72 trailing stop, New York hours 12-21 UTC.",
             "rules": {k: DEFAULT_RULES[k] for k in ("symbol", "mode", "levels", "lot", "step", "first_offset",
                                                     "initial_sl", "trail_distance", "trail_start", "trail_step",
                                                     "cooldown_s", "session_start_utc", "session_end_utc",
                                                     "max_spread", "daily_loss_pct", "contract")}
             | {"relay_hours": 0.0, "news_aside": "auto"}},
    "v10_1s": {"label": "Volatility 10 (1s) - 2026 tick test",
               "note": "+$5,577 on $1,000 at 0.5 lot in 2026, worst drawdown $1,736, worst week -$713. Wants about "
                       "$3,500 per 0.5 lot; blew a $200 account 6 times.",
               "rules": _SYN_COMMON | {"symbol": "Volatility 10 (1s) Index", "mode": "both", "levels": 20, "lot": 0.5,
                                       "step": 7.24, "first_offset": 8.69, "initial_sl": 28.96, "trail_distance": 28.96,
                                       "trail_step": 0.72, "max_spread": 1.0, "relay_hours": 0.0}},
    "v25": {"label": "Volatility 25 - 2026 tick test",
            "note": "+$3,220 on $1,000 at 0.5 lot in 2026, worst drawdown $1,882, worst week -$506. Unfilled grid "
                    "re-laid daily. Wants about $3,800 per 0.5 lot.",
            "rules": _SYN_COMMON | {"symbol": "Volatility 25 Index", "mode": "both", "levels": 20, "lot": 0.5,
                                    "step": 4.96, "first_offset": 5.96, "initial_sl": 19.86, "trail_distance": 19.86,
                                    "trail_step": 0.5, "max_spread": 0.75, "relay_hours": 24.0}},
    "ms4": {"label": "Multi Step 4 - 2026 tick test",
            "note": "+$1,204 on $1,000 at 0.1 lot in 2026, worst drawdown $457, worst week -$75. The calmest.",
            "rules": _SYN_COMMON | {"symbol": "Multi Step 4 Index", "mode": "reopen", "levels": 20, "lot": 0.1,
                                    "step": 5.2, "first_offset": 6.24, "initial_sl": 41.6, "trail_distance": 41.6,
                                    "trail_step": 0.52, "max_spread": 0.6, "relay_hours": 0.0}},
    "j50": {"label": "Jump 50 - 2026 tick test",
            "note": "+$889 on $1,000 at 0.01 lot in 2026, worst drawdown $334, worst week -$226. Its spread is about "
                    "6.6 points, so the spread limit is 10.",
            "rules": _SYN_COMMON | {"symbol": "Jump 50 Index", "mode": "reopen", "levels": 5, "lot": 0.01,
                                    "step": 97.7, "first_offset": 117.2, "initial_sl": 781.6, "trail_distance": 781.6,
                                    "trail_step": 9.77, "max_spread": 10.0, "relay_hours": 0.0}},
}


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
    if not 0 <= float(r.get("relay_hours") or 0) <= 24 * 7:
        e.append("relay_hours must be 0-168 (0 = never)")
    if str(r.get("news_aside") or "auto") not in NEWS_ASIDE:
        e.append(f"news_aside must be one of {', '.join(NEWS_ASIDE)}")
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
