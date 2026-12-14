"""
backend/wickwall/strategy.py - WICKWALL v2 per-instrument rules on top of core.py.

    PROFILES               the tested rules for each instrument (zones, filters, first target)
    CONFIRMATIONS          the entry checklist the Manual Trading page shows in bold
    build_zones_for()      every zone the profile maps, as of the newest bar
    events_for()           every confirmed zone touch in the frames (one pass per zone method, as in the research)
    selected()             the profile's filters for one event
    backtest()             the sequential one-position account (the report's numbers come from this)
    levels()               SL / TP1 / TP2 for a trade entered now, from the zone map (the manual panel uses this)

frames: {300: m5, 900: m15, 3600: h1, 14400: h4, 86400: d1}, each a DataFrame with t (open time, UTC epoch) o h l c.
"""
from __future__ import annotations

import numpy as np

from backend.wickwall import core as C

P15 = {"wick15", "pin15", "engulf15", "sweep15", "momo15", "star15", "ibreak15", "tweezer15", "dbl15"}

PATTERN_NAMES = {
    "wick": "wick rejection", "pin": "pin bar / hammer / shooting star", "engulf": "engulfing",
    "star": "morning / evening star", "tweezer": "tweezer", "ibreak": "inside-bar break", "momo": "momentum candle",
    "dbl": "double top / bottom", "tpl": "triple top / bottom", "hs": "head & shoulders", "sweep": "sweep and reclaim",
    "harami": "harami", "darkcloud": "piercing / dark cloud", "doji": "doji", "hangman": "hanging man / inverted hammer",
    "3crows": "three soldiers / crows", "3inside": "three inside", "3outside": "three outside", "wedge": "wedge",
}


def pattern_label(code: str) -> str:
    tf = "15m" if code.endswith("15") else "5m"
    base = code[:-2] if code.endswith("15") else code[:-1]
    return f"{tf} {PATTERN_NAMES.get(base, base)}"


PROFILES: dict[str, dict] = {
    "XAUUSD": {
        "label": "Gold",
        "zones": ("pdw", "clu4"),
        "no_entry_hours_utc": (7, 13),        # London morning lost money in the test
        "min_hour_utc": None,
        "trend_filter": False,
        "p1": 0.5,
        "spread": 0.6,
        "tested": {"trades": 161, "win": 0.68, "avg_r": 0.25, "pf": 1.75, "max_dd_r": 6.6},
    },
    "US Tech 100": {
        "label": "US Tech 100",
        "zones": ("piv1", "piv4"),
        "no_entry_hours_utc": None,
        "min_hour_utc": 7,
        "trend_filter": True,                  # daily trend (close vs 20-day EMA), or A+ against it
        "p1": 0.75,
        "spread": 2.0,
        "tested": {"trades": 100, "win": 0.73, "avg_r": 0.55, "pf": 3.00, "max_dd_r": 4.7},
    },
}
# Any other market on the chart (USDX, EURUSD, ...): zones to map and discuss, no trading rules. WICKWALL has not been
# tested there, so the page says so and the order panel stays on the tested markets.
GENERIC: dict = {"label": "", "zones": ("pdw", "clu4", "piv1"), "no_entry_hours_utc": None, "min_hour_utc": None,
                 "trend_filter": False, "p1": 0.5, "spread": 0.0, "tested": None}
ALIASES = {"GOLD": "XAUUSD", "XAU": "XAUUSD", "NAS100": "US Tech 100", "USTEC": "US Tech 100", "US100": "US Tech 100",
           "OTC_NDX": "US Tech 100", "FRXXAUUSD": "XAUUSD"}
COMMON = {"part": 0.5, "minz": 1.5, "maxz": 10.0, "buf": 0.1, "slmin": 0.25, "slmax": 2.0, "daystop": 2, "hold_s": 48 * 3600}

ZONE_METHOD_LABEL = {"pdw": "previous day / week high-low", "clu4": "4H multi-touch", "piv1": "1H first reaction",
                     "piv4": "4H first reaction", "clu15": "15m retested & rejected"}
# Extra zone layers the page can switch on. 15m multi-touch zones (a level price came back to and was rejected from at
# least twice), tested 13 Dec 2026 on the Deriv year: US Tech 100 337 trades, 62% won, +0.28R, +93.8R, max DD 8.0R
# (v2: 100 trades, 73%, +0.55R, +55.4R, 4.7R); gold 548 trades, +0.10R, max DD 12.9R (worse than v2).
LAYERS = {"clu15"}

CONFIRMATIONS = [
    "Price reaches the zone from the correct side: from BELOW for a sell, from ABOVE for a buy.",
    "A 15m candle touches the zone and does NOT close beyond it.",
    "That 15m candle shows a reversal: wick rejection, pin bar, engulfing, morning/evening star, tweezer, "
    "inside-bar break, momentum candle, 15m double top/bottom, or sweep-and-reclaim.",
    "A+ = a 5m pattern (wick, pin, engulfing, tweezer, star, double/triple top-bottom, H&S) confirms in the same 30 min.",
    "Enter at the 15m confirmation close. A+ option: wait for the next 5m candle to close your way; skip if it doesn't.",
    "Stop beyond the rejection's extreme + 0.1 ATR (min 0.25 ATR, skip if wider than 2 ATR).",
    "Next opposite zone must be at least 1.5R away. TP1 first, then the stop to breakeven, the rest to that zone "
    "(page default: 30% of the lots at TP1, 70% to the zone; 1-3 TPs are your choice on each order).",
    "Two losses today = done for the day.",
]
# What a trader can name as the confirmation that mattered most / least (the journal and the order panel suggest these)
CONFIRMATION_OPTIONS = (
    ["Zone already turned price before", "Approach from the correct side", "Zone retested and rejected (any timeframe)"]
    + [f"15m {v}" for v in PATTERN_NAMES.values()] + [f"5m {v}" for v in PATTERN_NAMES.values()]
    + ["Order flow: rejection candle's delta with the trade", "Order flow: absorption at the zone",
       "Order flow: momentum dying", "Dollar flow (USDX) with the trade", "Daily trend with the trade",
       "Session level (POC / VWAP / value area)", "News / fundamentals", "Room to the next zone (1.5R+)"]
)
PROFILE_RULES = {
    "XAUUSD": ["Zones: yesterday's high/low, last week's high/low, 4H multi-touch zones.",
               "No entries 07:00-13:00 UTC (08:00-14:00 Lagos).", "TP1 = 0.5R."],
    "US Tech 100": ["Zones: 1H and 4H first-reaction zones (flip once broken).",
                    "Trade with the daily trend, or A+ against it.", "No entries before 07:00 UTC.", "TP1 = 0.75R."],
}


# Where WICKWALL v2 (the tested rules) differs from the plan Chris described for his own zone wick-rejection trading.
# Shown on the page so the difference is a choice, not a surprise. Nothing here changes how the strategy trades.
PLAN_DIFFERENCES = [
    "Zones: your plan marks 4H/daily and 15m zones. WICKWALL maps yesterday/last week high-low and 4H multi-touch "
    "zones for gold, and 1H/4H first-reaction zones for US Tech; it maps no 15m zones. Add your own on the chart.",
    "A+: here A+ means a 5m pattern confirming the 15m one. In your plan A+ is a reversal at a daily zone (swing).",
    "Gold: no entries 08:00-14:00 Lagos; that window lost money in the test.",
    "US Tech: only with the daily trend unless A+, and no entries before 08:00 Lagos.",
    "Targets: TP1 is a fixed 0.5R (gold) or 0.75R (US Tech); only the runner goes to the next zone.",
]


def canonical(symbol: str) -> str | None:
    if symbol in PROFILES:
        return symbol
    up = (symbol or "").upper().replace(".", "").replace("_", " ").strip()
    for k in PROFILES:
        if k.upper() == up:
            return k
    return ALIASES.get(up.replace(" ", "")) or ALIASES.get(up)


def zone_set(frames: dict, method: str) -> list:
    d = frames
    if method == "pdw":
        return C.pdw_zones(d[86400], d[14400])
    if method == "clu4":
        return C.cluster_zones(d[14400], 14400, "clu4")
    if method == "piv1":
        return C.piv_zones(d[3600], 3600, "piv1", 3, 3, 3.0, 24, 10 * 86400)
    if method == "piv4":
        return C.piv_zones(d[14400], 14400, "piv4", 2, 2, 2.5, 12, 45 * 86400)
    if method == "clu15":
        return C.cluster_zones(d[900], 900, "clu15", age=10 * 86400)
    raise ValueError(method)


def events_for(frames: dict, profile: dict) -> list[dict]:
    out = []
    for m in profile["zones"]:
        ev = C.gen_events(None, frames, [], extra=zone_set(frames, m))
        for e in ev:
            pats = e["pats"]
            e["both"] = any(p.endswith("15") for p in pats) and any(p[-1] == "5" and not p.endswith("15") for p in pats)
            e["withD"] = e["s"] == e["trd"]
            e["method"] = m
        out += ev
    return out


def hour_ok(profile: dict, hr: int) -> bool:
    bad = profile.get("no_entry_hours_utc")
    if bad and bad[0] <= hr < bad[1]:
        return False
    mh = profile.get("min_hour_utc")
    return not (mh is not None and hr < mh)


def selected(profile: dict, e: dict) -> bool:
    if not (e["pats"] & P15):
        return False
    if not hour_ok(profile, int(e["hr"])):
        return False
    if profile.get("trend_filter") and not (e["withD"] or e["both"]):
        return False
    return True


def backtest(frames: dict, profile: dict, entry: str = "e0", cost: float | None = None) -> list[dict]:
    ev = events_for(frames, profile)
    return C.portfolio(ev, frames[300], profile["spread"] if cost is None else cost, lambda e: selected(profile, e),
                       daystop=COMMON["daystop"], entry=entry, p1=profile["p1"], part=COMMON["part"],
                       minz=COMMON["minz"], maxz=COMMON["maxz"])


def active_zones(frames: dict, profile: dict, now: int | None = None) -> list[dict]:
    """Zones alive at `now` (default: close of the newest 5m bar), as plain dicts for the API and the chart.
    A zone is dropped once a 15m candle closes 0.5 ATR through it (a flippable one comes back on the other side),
    when it expires, or after its maximum touches are used - the same lifecycle gen_events applies."""
    m15 = frames[900]
    a15 = C.atr(m15)
    now = int(now or (frames[300].t.values[-1] + 300))
    t15, c15 = m15.t.values, m15.c.values
    out = []
    for method in profile["zones"]:
        for z in zone_set(frames, method):
            if z.born > now:
                continue
            side, top, bot, born, flipped = z.side, z.top, z.bot, z.born, False
            alive = True
            age = getattr(z, "age", 30 * 86400)
            for j in np.flatnonzero((t15 + 900 > born) & (t15 + 900 <= now)):
                A = a15[j]
                broke = (side == "S" and c15[j] > top + 0.5 * A) or (side == "D" and c15[j] < bot - 0.5 * A)
                if broke:
                    if getattr(z, "flip", False) and not flipped:
                        side = "D" if side == "S" else "S"
                        born = int(t15[j] + 900)
                        flipped = True
                    else:
                        alive = False
                        break
            if not alive or now - born > age:
                continue
            out.append({"id": f"{method}:{z.origin}:{z.side}", "method": method, "method_label": ZONE_METHOD_LABEL[method],
                        "side": "SELL" if side == "S" else "BUY", "top": float(top), "bottom": float(bot),
                        "born": int(born), "origin": int(z.origin), "expires": int(born + age), "flipped": flipped,
                        "reactions": round(float(z.strength), 2)})
    # one box per price area and side: identical pdw levels from day and week, or a zone found by two methods
    out.sort(key=lambda z: (z["side"], z["bottom"]))
    merged: list[dict] = []
    for z in out:
        if merged and merged[-1]["side"] == z["side"] and z["bottom"] <= merged[-1]["top"] and \
                abs(z["top"] - merged[-1]["top"]) < 1e-9 and abs(z["bottom"] - merged[-1]["bottom"]) < 1e-9:
            continue
        merged.append(z)
    return merged


def nearest_opposite(zones: list[dict], side: str, price: float) -> float | None:
    """Edge of the next zone the trade would run into: nearest SELL zone bottom above a buy, BUY zone top below a sell."""
    if side == "BUY":
        c = [z["bottom"] for z in zones if z["side"] == "SELL" and z["bottom"] > price]
        return min(c) if c else None
    c = [z["top"] for z in zones if z["side"] == "BUY" and z["top"] < price]
    return max(c) if c else None


def levels(frames: dict, profile: dict, side: str, price: float, zones: list[dict] | None = None,
           sl_override: float | None = None) -> dict:
    """SL / TP1 / TP2 for a position opened now at `price`.

    SL: beyond the extreme of the last 30 minutes (6 x 5m) and of the zone being traded, + 0.1 x 15m ATR,
    clamped to 0.25-2 ATR (the rule). TP2: the next opposite zone. TP1: the profile's first target in R."""
    zones = zones if zones is not None else active_zones(frames, profile)
    m5, m15 = frames[300], frames[900]
    A = float(C.atr(m15)[-1])
    s = 1 if side == "BUY" else -1
    at = [z for z in zones if z["side"] == side and z["bottom"] - A <= price <= z["top"] + A]
    zone = min(at, key=lambda z: abs((z["top"] + z["bottom"]) / 2 - price)) if at else None
    notes = []
    if sl_override:
        stop = float(sl_override)
        notes.append("stop set by you")
    else:
        if s == 1:
            ext = float(m5.l.values[-6:].min())
            if zone:
                ext = min(ext, zone["bottom"])
        else:
            ext = float(m5.h.values[-6:].max())
            if zone:
                ext = max(ext, zone["top"])
        stop = ext - s * COMMON["buf"] * A
    r = s * (price - stop)
    if not sl_override and r < COMMON["slmin"] * A:
        stop = price - s * COMMON["slmin"] * A
        r = COMMON["slmin"] * A
        notes.append("stop widened to the 0.25 ATR minimum")
    if r <= 0:
        return {"ok": False, "error": "the stop is on the wrong side of the price"}
    too_wide = (not sl_override) and r > COMMON["slmax"] * A
    if too_wide:
        notes.append("stop wider than 2 ATR: the rule says skip this trade")
    r_eff = r + profile["spread"] / 2
    tgt = nearest_opposite(zones, side, price)
    rz = s * (tgt - price) / r_eff if tgt is not None else None
    room_ok = rz is not None and rz >= COMMON["minz"]
    if tgt is None:
        tp2 = price + s * 2 * r_eff
        notes.append("no opposite zone in range: target set at 2R")
    else:
        tp2 = price + s * min(rz, COMMON["maxz"]) * r_eff
        if not room_ok:
            notes.append(f"next zone only {rz:.2f}R away (rule needs 1.5R)")
    tp1 = price + s * profile["p1"] * r_eff
    return {"ok": True, "side": side, "entry": price, "sl": stop, "tp1": tp1, "tp2": tp2, "risk_price": r,
            "tp2_r": round(s * (tp2 - price) / r_eff, 2), "atr15": A, "zone": zone, "room_ok": room_ok,
            "too_wide": too_wide, "notes": notes}


# ── Take-profit plans (page orders) ──────────────────────────────────────────
# Tested on the Deriv year (same entries, stops and costs as v2; only the exits change, research/wickwall/multi_tp.py):
#   2 TPs, 30% at TP1 / 70% to the next zone   Gold +59.6R (v2 50/50: +40.3R)  US Tech +68.2R (+55.4R), same win rate
#   3 TPs, 25% TP1 / 25% halfway / 50% zone    Gold +53.4R                      US Tech +65.7R
#   1 TP at the next zone                      Gold +90.9R, 20% won, 18 losses in a row; US Tech +144R, 35% won
# After the first target fills, the rest of the trades move to breakeven.
TP_PLANS = {
    1: {"weights": [1.0], "targets": ["zone"], "names": ["Next zone"]},
    2: {"weights": [0.3, 0.7], "targets": ["p1", "zone"], "names": ["TP1", "Next zone"]},
    3: {"weights": [0.25, 0.25, 0.5], "targets": ["p1", "mid", "zone"], "names": ["TP1", "Halfway", "Next zone"]},
}
TP_PLAN_NOTES = {
    1: "One target at the next zone: the most profit in the test, but only 20-35% of trades win and losing runs are long.",
    2: "Tested best: 30% of the lots at TP1 (the rest then go to breakeven), 70% to the next zone.",
    3: "Third target halfway to the zone; tested a little below 2 TPs.",
}


def plan_targets(lv: dict, n: int) -> list[float]:
    """Target prices for an n-TP order from levels(): TP1, halfway TP1 -> next zone, next zone."""
    tp1, zone = float(lv["tp1"]), float(lv["tp2"])
    where = {"p1": tp1, "zone": zone, "mid": (tp1 + zone) / 2}
    return [where[x] for x in TP_PLANS[n]["targets"]]

