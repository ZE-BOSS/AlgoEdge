"""
backend/wickwall/review.py - did a trade follow the WICKWALL rules?

entry_checks()  at the moment of entry: at a zone, 15m confirmation, session, trend, daily stop, stop placement, room
exit_checks()   when it closed: took TP1 + breakeven, closed at the stop / the runner target, or by hand (needs a reason)
zone_checks()   a zone the trader marked: reactions, distance to price, overlap with the algorithm's map

Each returns [{"rule", "ok", "detail"}]; ok is None when it cannot be judged from the data.
"""
from __future__ import annotations

import numpy as np

from backend.wickwall import core as C
from backend.wickwall import strategy as S


def _bar_index(t: np.ndarray, ts: int, g: int) -> int:
    return int(np.searchsorted(t + g, ts, side="right") - 1)


def entry_checks(fr: dict, profile: dict, side: str, entry_ts: int, entry: float, sl: float,
                 zones: list[dict], losses_today: int, events: list[dict] | None = None) -> tuple[list[dict], dict]:
    s = 1 if side == "BUY" else -1
    m15 = fr[900]
    j = _bar_index(m15.t.values, entry_ts, 900)
    A = float(C.atr(m15)[max(j, 0)])
    hr = int((entry_ts // 3600) % 24)
    out: list[dict] = []
    at = [z for z in zones if z["side"] == side and z["bottom"] - A <= entry <= z["top"] + A]
    zone = min(at, key=lambda z: abs((z["top"] + z["bottom"]) / 2 - entry)) if at else None
    out.append({"rule": "At a WICKWALL zone", "ok": bool(zone),
                "detail": (f"{zone['method_label']} {zone['bottom']:.2f}-{zone['top']:.2f}" if zone
                           else "no zone on this side within 1 ATR of the entry")})
    events = events if events is not None else S.events_for(fr, profile)
    near = [e for e in events if e["s"] == s and entry_ts - 1800 <= e["t"] <= entry_ts + 60 and (e["pats"] & S.P15)]
    ev = max(near, key=lambda e: (e["both"], e["t"])) if near else None
    out.append({"rule": "15m confirmation before entry", "ok": bool(ev),
                "detail": (", ".join(sorted(S.pattern_label(p) for p in ev["pats"])) if ev
                           else "no confirmed 15m reversal in the 30 minutes before entry")})
    out.append({"rule": "Session", "ok": S.hour_ok(profile, hr), "detail": f"entered {hr:02d}:xx UTC"})
    if profile.get("trend_filter"):
        trend_ok = bool(ev and (ev["withD"] or ev["both"]))
        out.append({"rule": "With the daily trend (or A+)", "ok": trend_ok if ev else None,
                    "detail": ("with trend" if ev and ev["withD"] else "A+ against trend" if ev and ev["both"] else
                               "against the trend" if ev else "no setup to judge")})
    out.append({"rule": "Fewer than 2 losses today", "ok": losses_today < S.COMMON["daystop"],
                "detail": f"{losses_today} loss(es) before this trade"})
    r = s * (entry - sl) if sl else 0.0
    if not sl:
        out.append({"rule": "Stop beyond the rejection", "ok": False, "detail": "no stop loss on the position"})
    else:
        ok = r > 0 and r <= S.COMMON["slmax"] * A
        if ev is not None:
            ok = ok and s * (ev["ext"] - sl) >= -0.05 * A
        out.append({"rule": "Stop beyond the rejection, within 2 ATR", "ok": ok,
                    "detail": f"risk {r:.2f} = {r / A:.2f} ATR" + (f"; rejection extreme {ev['ext']:.2f}" if ev else "")})
    tgt = S.nearest_opposite(zones, side, entry)
    rz = (s * (tgt - entry) / r) if (tgt is not None and r > 0) else None
    out.append({"rule": "Next opposite zone at least 1.5R away", "ok": (rz is not None and rz >= S.COMMON["minz"]) if rz is not None else None,
                "detail": f"{rz:.2f}R to {tgt:.2f}" if rz is not None else "no opposite zone in range"})
    info = {"grade": ("A+" if ev["both"] else "A") if ev else "-", "zone": zone,
            "confirmations": sorted(S.pattern_label(p) for p in ev["pats"]) if ev else []}
    return out, info


def exit_checks(fr: dict, side: str, entry: float, sl: float, tp1: float | None, tp2: float | None,
                open_ts: int, close_ts: int, exit_price: float, tp1_done: bool,
                leg: str | None = None, target_name: str = "TP2") -> tuple[list[dict], str]:
    """leg="tp1": the trade that closes itself at TP1 (outcome TP1, SL or HAND). Otherwise a middle target, a runner
    or a single position: its own target (`target_name`: TP2, TP3 or TP), SL, TP1+BE or HAND. tp2 is that trade's own
    target."""
    s = 1 if side == "BUY" else -1
    if leg == "tp1":
        r = s * (entry - sl) if sl else None
        tol = (abs(r) * 0.1) if r else 0.0
        if tp1 is not None and s * (exit_price - tp1) >= -tol:
            outcome = "TP1"
        elif sl and abs(exit_price - sl) <= tol:
            outcome = "SL"
        else:
            outcome = "HAND"
        return [{"rule": "Closed by the plan (stop or TP1)", "ok": outcome != "HAND",
                 "detail": {"TP1": "took TP1", "SL": "stopped out",
                            "HAND": "closed by hand: write why in the journal"}[outcome]}], outcome
    m5 = fr[300]
    seg = (m5.t.values + 300 > open_ts) & (m5.t.values <= close_ts)
    best = (m5.h.values[seg].max() if s == 1 else m5.l.values[seg].min()) if seg.any() else exit_price
    reached_tp1 = tp1 is not None and s * (best - tp1) >= 0
    r = s * (entry - sl) if sl else None
    tol = (abs(r) * 0.1) if r else 0.0
    if tp2 and s * (exit_price - tp2) >= -tol:
        outcome = target_name
    elif sl and abs(exit_price - sl) <= tol:
        outcome = "SL"
    elif tp1_done and abs(exit_price - entry) <= max(tol, 1e-9) * 2:
        outcome = "TP1+BE"
    else:
        outcome = "HAND"
    out = []
    if tp1 is not None:
        out.append({"rule": "TP1 taken, then stop to breakeven", "ok": (tp1_done if reached_tp1 else None),
                    "detail": ("TP1 reached and taken" if reached_tp1 and tp1_done else
                               "TP1 reached but the stop was not moved" if reached_tp1 else "TP1 never reached")})
    out.append({"rule": "Closed by the plan (stop, breakeven or target)", "ok": outcome != "HAND",
                "detail": {"SL": "stopped out", "TP1+BE": "breakeven after TP1",
                           "HAND": "closed by hand: write why in the journal"}.get(outcome, f"reached its target ({outcome})")})
    return out, outcome


def rejections(df, top: float, bot: float, side: str, gap: int = 3) -> tuple[int, int | None]:
    """Times price came into [bot, top] and closed back out the zone's way (a retest that was rejected), counted once
    per visit (bars within `gap` of each other are one visit). side SELL: entered from below, closed below; BUY: the
    mirror; BOTH: either. Returns (visits rejected, time of the last one)."""
    if not len(df):
        return 0, None
    h, l, c, t = df.h.values, df.l.values, df.c.values, df.t.values  # noqa: E741
    hit = np.zeros(len(df), bool)
    if side in ("SELL", "BOTH"):
        hit |= (h >= bot) & (c < bot)
    if side in ("BUY", "BOTH"):
        hit |= (l <= top) & (c > top)
    idx = np.flatnonzero(hit)
    if not len(idx):
        return 0, None
    visits = 1 + int(np.sum(np.diff(idx) > gap))
    return visits, int(t[idx[-1]])


def zone_checks(fr: dict, profile: dict, zone: dict, auto: list[dict]) -> list[dict]:
    """A trader-marked zone against the rules the algorithm uses for its own."""
    m15, h4 = fr[900], fr[14400]
    A4 = float(C.atr(h4)[-1])
    top, bot = float(zone["top"]), float(zone["bottom"])
    price = float(m15.c.values[-1])
    lookback = h4.iloc[-360:]
    touches = int(((lookback.h.values >= bot) & (lookback.l.values <= top)).sum())
    sh, sl_ = C.swings(lookback.h.values, lookback.l.values, 2)
    piv_in = int((sh & (lookback.h.values >= bot) & (lookback.h.values <= top + 0.25 * A4)).sum() +
                 (sl_ & (lookback.l.values <= top) & (lookback.l.values >= bot - 0.25 * A4)).sum())
    overlap = [a for a in auto if a["bottom"] <= top and a["top"] >= bot]
    height = top - bot
    side = (zone.get("side") or "BOTH").upper()
    rej = {name: rejections(fr[g].iloc[-n:], top, bot, side)[0] for name, g, n in
           (("15m", 900, 900), ("1H", 3600, 700), ("4H", 14400, 360))}
    total = sum(rej.values())
    return [
        {"rule": "Retested and rejected (any timeframe)", "ok": total >= 2,
         "detail": f"{rej['15m']}x on 15m, {rej['1H']}x on 1H, {rej['4H']}x on 4H (closed back out of the zone)"},
        {"rule": "Price reversed here before (4H swings inside the zone)", "ok": piv_in >= 1,
         "detail": f"{piv_in} 4H swing point(s) in the last 60 days; {touches} 4H candles touched it"},
        {"rule": "Zone height 0.15-1.0 x 4H ATR", "ok": 0.15 * A4 <= height <= 1.0 * A4,
         "detail": f"{height:.2f} = {height / A4:.2f} x 4H ATR"},
        {"rule": "Matches the algorithm's map", "ok": bool(overlap) if overlap else None,
         "detail": (", ".join(sorted({o['method_label'] for o in overlap})) if overlap else "no algorithm zone here (fine if you see something it can't)")},
        {"rule": "Distance from price", "ok": None,
         "detail": f"{abs(price - (top + bot) / 2) / A4:.2f} x 4H ATR from {price:.2f}"},
    ]
