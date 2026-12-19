"""
backend/wickwall/playbook.py - VOL PLAYBOOK v2 (the Dec 2026 research's winners on the Deriv volatility indices),
for the Manual Trading page: levels on the chart, setups as they confirm, alerts and one-tap trades.

A line-by-line port of tradingview/vol_playbook_v2.pine (the script on the "AE video strategy tests" layout), so
the platform shows what TradingView shows:

    ZONE-4H  a zone (4H swing highs/lows that held, previous day/week high-low, or a 4H order block followed by a
             fair value gap), a confirmation on the 4H candle (touch and close back, wick, pin bar, engulfing,
             morning/evening star, double bottom/top, or the QL dip) and an optional trend filter
    VTR-4H   the trend rider: in an UP direction buy the pullback to EMA20, in a DOWN direction sell the rally

Entry at the 4H candle's close, stop beyond the candle / zone + 0.1 ATR (0.3-3 ATR), target in R or at the next
zone, out after a day (6 candles) or a week (30), optional breakeven at +1R. One trade at a time per index, as the
script trades. Each index uses its own tested setup (PRESETS, from research/r2612/out/lab/presets_v2.json).

Pine semantics kept: zones are those known before the candle; day/week levels are the previous completed day/week;
the entry fills at the signal candle's close; the exit order is first set at the next candle's close (so the first
candle after entry has no intrabar exit, as on TradingView with process_orders_on_close), then stop / target fill
intrabar (a gap fills at the open), breakeven and the time exit act at candle closes.

frames: h4 / d1 DataFrames with t (open time, UTC epoch) o h l c, closed candles only.

The candles are TradingView's, not MT5's: TradingView builds Deriv's 4H candles and days from midnight Eastern
European time (22:00 / 02:00 ... UTC in winter, 21:00 / 01:00 ... in summer), MT5 from 00:00 UTC. The script was
tested on TradingView's, and on V90 (1s) Jan-Sep 2026 the port reproduces TradingView's trades month by month on
them (+16.9R, 41% won) - on MT5's 00:00 candles the same rules made +2.1R (37%). So the live scan rebuilds
TradingView's candles from MT5's 1-hour bars (tv_candles), and its setups are the ones TradingView shows.
"""
from __future__ import annotations

import math
import re
import time

import numpy as np
import pandas as pd

H4, D1 = 14400, 86400
TV_TZ = "Europe/Athens"                 # TradingView's session clock for Deriv: candles start at its midnight
H1_COUNT = 6500                         # about 270 days of 1-hour bars: ~1,600 4H candles of history

# [engine(0 zone, 1 VTR), trigger, zone, trend filter, target R (-1 = next zone), hold bars, breakeven, grade]
PRESETS: dict[str, list[float]] = {
    "VOLATILITY_90_1S_INDEX": [0, 0, 1, 0, 2.0, 30, 0, 2],
    "VOLATILITY_10_1S_INDEX": [0, 0, 1, 1, 1.0, 30, 0, 2],
    "VOLATILITY_10_INDEX": [0, 6, 7, 2, 3.0, 6, 0, 2],
    "VOLATILITY_15_1S_INDEX": [0, 5, 2, 0, 3.0, 30, 0, 2],
    "VOLATILITY_15_INDEX": [0, 6, 2, 0, 1.5, 6, 0, 1],
    "VOLATILITY_25_1S_INDEX": [0, 5, 1, 0, 2.0, 6, 1, 2],
    "VOLATILITY_25_INDEX": [1, 0, 0, 0, 2.0, 6, 0, 2],
    "VOLATILITY_30_1S_INDEX": [0, 0, 4, 1, 1.0, 6, 0, 0],
    "VOLATILITY_30_INDEX": [0, 1, 2, 0, 1.5, 30, 0, 1],
    "VOLATILITY_50_1S_INDEX": [0, 6, 7, 3, 1.5, 30, 0, 2],
    "VOLATILITY_50_INDEX": [0, 2, 2, 0, 2.0, 6, 1, 2],
    "VOLATILITY_75_1S_INDEX": [1, 0, 0, 0, 3.0, 6, 1, 2],
    "VOLATILITY_75_INDEX": [0, 5, 2, 0, 3.0, 6, 0, 2],
    "VOLATILITY_90_INDEX": [0, 0, 4, 4, 2.0, 6, 1, 1],
    "VOLATILITY_100_1S_INDEX": [0, 1, 7, 1, 1.5, 30, 0, 2],
    "VOLATILITY_100_INDEX": [0, 7, 4, 1, 1.0, 6, 0, 2],
    "VOLATILITY_150_1S_INDEX": [1, 0, 0, 0, 1.0, 30, 0, 2],
    "VOLATILITY_5_1S_INDEX": [0, 0, 4, 0, -1.0, 6, 1, 1],
    "VOLATILITY_5_INDEX": [0, 5, 2, 0, 1.5, 30, 0, 1],
}
# [round-trip cost in price (spread + swap allowance), Deriv minimum lot, lot step]
SPECS: dict[str, tuple[float, float, float]] = {
    "VOLATILITY_10_1S_INDEX": (0.377, 0.5, 0.01), "VOLATILITY_10_INDEX": (0.2015, 0.5, 0.01),
    "VOLATILITY_15_1S_INDEX": (0.7423, 0.2, 0.01), "VOLATILITY_15_INDEX": (5.7759, 0.1, 0.01),
    "VOLATILITY_25_1S_INDEX": (80.99, 0.005, 0.001), "VOLATILITY_25_INDEX": (0.2808, 0.5, 0.01),
    "VOLATILITY_30_1S_INDEX": (0.949, 0.2, 0.01), "VOLATILITY_30_INDEX": (13.4953, 0.05, 0.01),
    "VOLATILITY_50_1S_INDEX": (58.682, 0.005, 0.001), "VOLATILITY_50_INDEX": (0.0208, 4.0, 0.01),
    "VOLATILITY_75_1S_INDEX": (1.378, 0.05, 0.001), "VOLATILITY_75_INDEX": (14.638, 0.01, 0.001),
    "VOLATILITY_90_1S_INDEX": (4.1873, 0.1, 0.01), "VOLATILITY_90_INDEX": (61.6798, 0.05, 0.01),
    "VOLATILITY_100_1S_INDEX": (0.455, 1.0, 0.01), "VOLATILITY_100_INDEX": (0.299, 1.0, 0.01),
    "VOLATILITY_150_1S_INDEX": (0.065, 1.0, 0.001), "VOLATILITY_5_1S_INDEX": (1.846, 0.05, 0.01),
    "VOLATILITY_5_INDEX": (1.82, 0.05, 0.01),
}
TRIG_NAMES = ["touch", "wick", "pin bar", "engulfing", "star", "double bottom/top", "any rejection", "QL dip"]
FILT_NAMES = ["", " · daily EMA", " · daily structure", " · 4H structure", " · 4H EMA", " · daily+4H structure",
              " · daily EMA+4H structure"]
GRADE_NOTE = {2: "Tested: profitable in each year tested", 1: "Paper-trade first: short history or a fragile result",
              0: "Nothing passed on this index: not recommended"}
CONFIRMATIONS = [
    "Only on the 4-hour chart, at the candle's close: nothing before the candle closes",
    "ZONE-4H: price came into a zone that held before (4H swing, previous day/week high-low, or OB+FVG) and the "
    "candle confirmed it (the index's own confirmation) - with the trend if the index has a filter",
    "VTR-4H: the direction is UP (EMA20 over EMA50 and the day's close over its EMA20) and a candle dips to EMA20 and "
    "closes back above it, green - or the mirror for DOWN",
    "Stop beyond the candle (or the zone) + 0.1 ATR; skip it if the stop is wider than 3 ATR",
    "Target in R (or the next zone); out after a day or a week of candles; breakeven at +1R where the index uses it",
    "One trade at a time per index",
]


def ticker(symbol: str) -> str:
    """MT5 name -> TradingView ticker: 'Volatility 90 (1s) Index' -> 'VOLATILITY_90_1S_INDEX'."""
    s = re.sub(r"[()]", "", (symbol or "").upper())
    return re.sub(r"[^A-Z0-9]+", "_", s).strip("_")


def mt5_name(tk: str) -> str:
    """'VOLATILITY_90_1S_INDEX' -> 'Volatility 90 (1s) Index'."""
    m = re.match(r"VOLATILITY_(\d+)(_1S)?_INDEX$", tk)
    if not m:
        return tk
    return f"Volatility {m.group(1)}{' (1s)' if m.group(2) else ''} Index"


def has_setup(symbol: str) -> bool:
    return ticker(symbol) in PRESETS


def setup(symbol: str) -> dict | None:
    tk = ticker(symbol)
    p = PRESETS.get(tk)
    if p is None:
        return None
    eng, trg, zm, fc, tp_r, hold, be, grade = int(p[0]), int(p[1]), int(p[2]), int(p[3]), float(p[4]), int(p[5]), \
        p[6] == 1, int(p[7])
    cost, vmin, vstep = SPECS.get(tk, (0.0, 0.01, 0.01))
    zone_name = {1: "4H swing zones", 2: "day/week levels", 4: "OB+FVG"}.get(zm, "all zones")
    tail = (" · " + ("next zone" if tp_r < 0 else f"{tp_r:g}R") + (" day" if hold == 6 else " week")
            + (" +BE" if be else ""))
    name = ("VTR-4H trend rider" if eng == 1 else f"ZONE-4H {TRIG_NAMES[max(0, trg)]} at {zone_name}{FILT_NAMES[max(0, fc)]}") + tail
    return {"ticker": tk, "symbol": mt5_name(tk), "engine": eng, "trigger": trg, "zone": zm, "filter": fc,
            "tp_r": tp_r, "hold": hold, "be": be, "grade": grade, "grade_note": GRADE_NOTE.get(grade, ""),
            "name": name, "cost": cost, "lot_min": vmin, "lot_step": vstep}


def instruments() -> list[dict]:
    out = [setup(mt5_name(k)) for k in PRESETS]
    return sorted(out, key=lambda x: (-x["grade"], x["symbol"] != "Volatility 90 (1s) Index", x["symbol"]))


# ── indicators, as Pine computes them ────────────────────────────────────────
def _ema(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    a = 2.0 / (n + 1)
    out[n - 1] = float(np.mean(x[:n]))
    for i in range(n, len(x)):
        out[i] = a * x[i] + (1 - a) * out[i - 1]
    return out


def _rma(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    out[n - 1] = float(np.mean(x[:n]))
    for i in range(n, len(x)):
        out[i] = (out[i - 1] * (n - 1) + x[i]) / n
    return out


def _atr(h, l, c, n=14) -> np.ndarray:
    pc = np.concatenate([[np.nan], c[:-1]])
    tr = np.where(np.isnan(pc), h - l, np.maximum(h - l, np.maximum(np.abs(h - pc), np.abs(l - pc))))
    return _rma(tr, n)


def _rsi(c: np.ndarray, n: int) -> np.ndarray:
    d = np.diff(c, prepend=np.nan)
    up = np.where(d > 0, d, 0.0)
    dn = np.where(d < 0, -d, 0.0)
    up[0] = dn[0] = np.nan
    ru, rd = _rma(up[1:], n), _rma(dn[1:], n)
    out = np.full(len(c), np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        r = np.where(rd == 0, 100.0, np.where(ru == 0, 0.0, 100 - 100 / (1 + ru / rd)))
    out[1:] = r
    return out


def _bias(h, l, c) -> np.ndarray:
    """Structure bias: the direction of the last close beyond a confirmed 2-bar swing (Pine f_bias)."""
    b, lh, ll = 0, None, None
    out = np.zeros(len(c), dtype=int)
    for i in range(len(c)):
        if i >= 4:
            if h[i - 2] == h[i - 4:i + 1].max():
                lh = h[i - 2]
            if l[i - 2] == l[i - 4:i + 1].min():
                ll = l[i - 2]
        if lh is not None and c[i] > lh:
            b, lh = 1, None
        if ll is not None and c[i] < ll:
            b, ll = -1, None
        out[i] = b
    return out


def _local_start(t: np.ndarray, unit: str) -> np.ndarray:
    """UTC epoch of the local (TV_TZ) day or week (Monday) start that contains each UTC epoch in t."""
    loc = pd.to_datetime(np.asarray(t, dtype=np.int64), unit="s", utc=True).tz_convert(TV_TZ)
    day = loc.tz_localize(None).normalize()
    if unit == "W":
        day = day - pd.to_timedelta(day.dayofweek, unit="D")
    back = day.tz_localize(TV_TZ, ambiguous=False, nonexistent="shift_forward")
    return (back.tz_convert("UTC").asi8 // 10**9).astype(np.int64)


def _prev_period(t4: np.ndarray, d1, period: str):
    """For each 4H candle: the previous completed (local) day's or week's high and low, and for days its close,
    EMA20 and structure bias (Pine's request.security(..., x[1], lookahead_on)). d1 holds the local days."""
    dt = d1.t.values.astype(np.int64)
    dh, dl, dc = d1.h.values.astype(float), d1.l.values.astype(float), d1.c.values.astype(float)
    nan = np.nan
    if period == "W":
        wk = _local_start(dt, "W")
        keys = np.unique(wk)
        hh = np.array([dh[wk == k].max() for k in keys])
        ll = np.array([dl[wk == k].min() for k in keys])
        idx = np.searchsorted(keys, _local_start(t4, "W"), side="left") - 1   # the last week before the candle's
        ok = idx >= 0
        j = np.clip(idx, 0, None)
        return np.where(ok, hh[j], nan), np.where(ok, ll[j], nan)
    em = _ema(dc, 20)
    ms = _bias(dh, dl, dc)
    idx = np.searchsorted(dt, _local_start(t4, "D"), side="left") - 1            # the last day before the candle's
    ok = idx >= 0
    j = np.clip(idx, 0, None)
    return (np.where(ok, dh[j], nan), np.where(ok, dl[j], nan), np.where(ok, dc[j], nan), np.where(ok, em[j], nan),
            np.where(ok, ms[j], 0))


# ── the whole script over the candles ────────────────────────────────────────
def run(symbol: str, h4, d1, st: dict | None = None) -> dict:
    """Signals, trades (the script's one-at-a-time book), the zones and levels known now, and the direction."""
    st = st or setup(symbol)
    if st is None:
        raise ValueError(f"no VOL PLAYBOOK setup for {symbol}")
    t = h4.t.values.astype(np.int64)
    o, h, l, c = (h4[k].values.astype(float) for k in ("o", "h", "l", "c"))
    n = len(c)
    atr = _atr(h, l, c)
    pdh, pdl, dcl, dem, dms = _prev_period(t, d1, "D")
    pwh, pwl = _prev_period(t, d1, "W")
    hms = _bias(h, l, c)
    de = np.sign(dcl - dem)
    e20, e50 = _ema(c, 20), _ema(c, 50)
    he = np.sign(e20 - e50)
    r2 = _rsi(c, 2)
    eng, trg, zm, fc = st["engine"], st["trigger"], st["zone"], st["filter"]
    tp_r, hold, use_be, cost = st["tp_r"], st["hold"], st["be"], st["cost"]

    def trend_ok(i, s):
        return {0: True, 1: de[i] == s, 2: dms[i] == s, 3: hms[i] == s, 4: he[i] == s,
                5: dms[i] == s and hms[i] == s, 6: de[i] == s and hms[i] == s}.get(fc, False)

    ph: list[float] = []
    pl: list[float] = []
    dB: list[float] = []
    dT: list[float] = []
    sB: list[float] = []
    sT: list[float] = []
    eqI: list[int] = []
    eqL: list[float] = []
    epI: list[int] = []
    epH: list[float] = []
    signals: list[dict] = []
    trades: list[dict] = []
    pos = None                                         # the open trade
    for i in range(n):
        A = atr[i]
        # ── the open trade: exits during this candle (the exit order exists from the 2nd candle after entry) ──
        if pos is not None and i >= pos["i"] + 2:
            s, stp, tgt = pos["s"], pos["stop"], pos["tgt"]
            hit_s = (l[i] <= stp) if s == 1 else (h[i] >= stp)
            hit_t = (h[i] >= tgt) if s == 1 else (l[i] <= tgt)
            px = why = None
            if hit_s and hit_t:                         # both: the extreme nearer the open came first
                near_hi = (h[i] - o[i]) <= (o[i] - l[i])
                first_stop = (s == -1 and near_hi) or (s == 1 and not near_hi)
                px, why = (stp, "BE" if pos["be_done"] else "SL") if first_stop else (tgt, "TP")
            elif hit_s:
                px, why = stp, "BE" if pos["be_done"] else "SL"
            elif hit_t:
                px, why = tgt, "TP"
            if px is not None:
                if why == "TP":                         # a gap through the target fills at the open
                    if (s == 1 and o[i] > tgt) or (s == -1 and o[i] < tgt):
                        px = o[i]
                elif (s == 1 and o[i] < stp) or (s == -1 and o[i] > stp):
                    px = o[i]                           # a gap through the stop fills at the open
                _close(pos, i, t, px, why, trades, cost)
                pos = None
        # entry-TF swings for the double bottom / top (pushed before the signal)
        if i >= 4:
            if l[i - 2] == l[i - 4:i + 1].min():
                eqI.append(i - 2)
                eqL.append(l[i - 2])
            if h[i - 2] == h[i - 4:i + 1].max():
                epI.append(i - 2)
                epH.append(h[i - 2])
        side, ext, nzz, ok_p, stp_p, tgt_p, rr_p, why_lv = 0, None, None, False, None, None, None, None
        if not np.isnan(A) and i >= 3:
            rng, body = h[i] - l[i], abs(c[i] - o[i])
            upw, dnw = h[i] - max(o[i], c[i]), min(o[i], c[i]) - l[i]
            # supports / resistances known before this candle
            sup = [(x, 1) for x in pl]
            res = [(x, 1) for x in ph]
            if not np.isnan(pdh[i]):
                sup += [(pdl[i], 2), (pdh[i], 2)]
                res += [(pdh[i], 2), (pdl[i], 2)]
            if not np.isnan(pwh[i]):
                sup += [(pwl[i], 2), (pwh[i], 2)]
                res += [(pwh[i], 2), (pwl[i], 2)]
            zB = {1: False, 2: False, 4: False}
            zS = {1: False, 2: False, 4: False}
            qB = {1: False, 2: False, 4: False}
            qS = {1: False, 2: False, 4: False}
            lvB = lvS = nzB = nzS = None
            for lv, b in sup:
                if l[i] <= lv + 0.1 * A and c[i] > lv and c[i - 1] > lv:
                    zB[b] = True
                    lvB = lv if lvB is None else min(lvB, lv)
                if l[i] <= lv + 0.1 * A and c[i] > lv - 0.3 * A and c[i - 1] > lv:
                    qB[b] = True
                if lv < c[i]:
                    nzS = lv if nzS is None else max(nzS, lv)
            for lv, b in res:
                if h[i] >= lv - 0.1 * A and c[i] < lv and c[i - 1] < lv:
                    zS[b] = True
                    lvS = lv if lvS is None else max(lvS, lv)
                if h[i] >= lv - 0.1 * A and c[i] < lv + 0.3 * A and c[i - 1] < lv:
                    qS[b] = True
                if lv > c[i]:
                    nzB = lv if nzB is None else min(nzB, lv)
            for bot, top in zip(dB, dT):
                if l[i] <= top and c[i] > bot and c[i - 1] > top:
                    zB[4] = True
                    lvB = bot if lvB is None else min(lvB, bot)
                if l[i] <= top and c[i] > bot - 0.3 * A and c[i - 1] > top:
                    qB[4] = True
                if top < c[i]:
                    nzS = top if nzS is None else max(nzS, top)
            for bot, top in zip(sB, sT):
                if h[i] >= bot and c[i] < top and c[i - 1] < bot:
                    zS[4] = True
                    lvS = top if lvS is None else max(lvS, top)
                if h[i] >= bot and c[i] < top + 0.3 * A and c[i - 1] < bot:
                    qS[4] = True
                if bot > c[i]:
                    nzB = bot if nzB is None else min(nzB, bot)

            def zone_ok(a):
                return (zm == 1 and a[1]) or (zm == 2 and a[2]) or (zm == 4 and a[4]) or (zm == 7 and (a[1] or a[2] or a[4]))

            # confirmations
            b2 = abs(c[i - 2] - o[i - 2])
            star_b = (c[i - 2] < o[i - 2] and b2 >= 0.5 * (h[i - 2] - l[i - 2]) and abs(c[i - 1] - o[i - 1]) <= 0.5 * b2
                      and c[i] > o[i] and c[i] > (o[i - 2] + c[i - 2]) / 2)
            star_s = (c[i - 2] > o[i - 2] and b2 >= 0.5 * (h[i - 2] - l[i - 2]) and abs(c[i - 1] - o[i - 1]) <= 0.5 * b2
                      and c[i] < o[i] and c[i] < (o[i - 2] + c[i - 2]) / 2)
            wk_b, pn_b = dnw >= 0.5 * rng, dnw >= 0.6 * rng and body <= 0.3 * rng
            eg_b = c[i] > o[i] and c[i - 1] < o[i - 1] and c[i] >= o[i - 1] and o[i] <= c[i - 1]
            wk_s, pn_s = upw >= 0.5 * rng, upw >= 0.6 * rng and body <= 0.3 * rng
            eg_s = c[i] < o[i] and c[i - 1] > o[i - 1] and c[i] <= o[i - 1] and o[i] >= c[i - 1]

            def dbl(buy):
                II, VV = (eqI, eqL) if buy else (epI, epH)
                hit = False
                for k in range(len(II) - 1, max(0, len(II) - 8) - 1, -1):
                    d = i - II[k]
                    if 6 <= d <= 60 and abs(VV[k] - (l[i] if buy else h[i])) <= 0.3 * A:
                        hit = True
                return hit and (c[i] > o[i] if buy else c[i] < o[i])

            def trig_ok(wk, pn, eg, sr, buy):
                return {0: True, 1: wk, 2: pn, 3: eg, 4: sr, 5: dbl(buy) if trg == 5 else False,
                        6: wk or pn or eg or sr}.get(trg, False)

            if eng == 1:
                if i >= 60 and not (np.isnan(e20[i]) or np.isnan(e50[i])):
                    up = e20[i] > e50[i] and de[i] == 1
                    dn = e20[i] < e50[i] and de[i] == -1
                    if up and l[i] <= e20[i] and c[i] > e20[i] and c[i] > o[i]:
                        side, ext = 1, float(l[max(0, i - 5):i + 1].min())
                    elif dn and h[i] >= e20[i] and c[i] < e20[i] and c[i] < o[i]:
                        side, ext = -1, float(h[max(0, i - 5):i + 1].max())
            elif trg == 7:
                cr = r2[i] + (0.0 if np.isnan(r2[i - 1]) else r2[i - 1])
                down3 = c[i] < c[i - 1] < c[i - 2] < c[i - 3]
                up3 = c[i] > c[i - 1] > c[i - 2] > c[i - 3]
                qd_b = down3 or cr < 35 or (c[i] - l[i]) <= 0.2 * rng
                qd_s = up3 or cr > 165 or (h[i] - c[i]) <= 0.2 * rng
                if zone_ok(qS) and qd_s and trend_ok(i, -1):
                    side, ext, nzz = -1, (h[i] if lvS is None else max(h[i], lvS)) + 0.15 * A, nzS
                elif zone_ok(qB) and qd_b and trend_ok(i, 1):
                    side, ext, nzz = 1, (l[i] if lvB is None else min(l[i], lvB)) - 0.15 * A, nzB
            else:
                if zone_ok(zS) and trig_ok(wk_s, pn_s, eg_s, star_s, False) and trend_ok(i, -1):
                    side, ext, nzz = -1, (max(h[i], h[i - 1]) if star_s else h[i]), nzS
                elif zone_ok(zB) and trig_ok(wk_b, pn_b, eg_b, star_b, True) and trend_ok(i, 1):
                    side, ext, nzz = 1, (min(l[i], l[i - 1]) if star_b else l[i]), nzB
            if side:
                stp_p = ext - side * 0.1 * A
                r = side * (c[i] - stp_p)
                if r < 0.3 * A:
                    stp_p, r = c[i] - side * 0.3 * A, 0.3 * A
                ok_p = r <= 3 * A
                why_lv = None if ok_p else "stop wider than 3 ATR"
                rr_p = r + cost / 2
                tgt_p = c[i] + side * tp_r * rr_p
                if tp_r < 0:
                    if nzz is None:
                        ok_p, why_lv = False, "no next zone"
                    else:
                        rz = side * (nzz - c[i]) / rr_p
                        if rz < 1.0:
                            ok_p, why_lv = False, "next zone closer than 1R"
                        tgt_p = c[i] + side * min(rz, 5.0) * rr_p
        if side:
            taken = ok_p and pos is None
            sig = {"i": i, "time": int(t[i] + H4), "bar_time": int(t[i]), "side": "BUY" if side == 1 else "SELL",
                   "entry": float(c[i]), "sl": float(stp_p), "tp": float(tgt_p), "risk": float(rr_p),
                   "valid": bool(ok_p), "taken": bool(taken),
                   "skip_reasons": ([why_lv] if why_lv else []) + ([] if pos is None or not ok_p else ["a trade is already open"])}
            signals.append(sig)
            if taken:
                pos = {"i": i, "s": side, "entry": float(c[i]), "stop": float(stp_p), "tgt": float(tgt_p),
                       "rr": float(rr_p), "be_done": False, "time": int(t[i] + H4), "side": sig["side"],
                       "sl0": float(stp_p)}
        # ── the open trade at this candle's close: breakeven, the exit order's first check, the time exit ──
        if pos is not None and i > pos["i"]:
            s = pos["s"]
            if use_be and not pos["be_done"] and s * ((h[i] if s == 1 else l[i]) - pos["entry"]) >= pos["rr"]:
                pos["stop"], pos["be_done"] = pos["entry"] + s * cost, True
            if i == pos["i"] + 1:                       # the exit order goes in now: filled at once if already crossed
                if (s == 1 and c[i] <= pos["stop"]) or (s == -1 and c[i] >= pos["stop"]):
                    _close(pos, i, t, c[i], "BE" if pos["be_done"] else "SL", trades, cost)
                    pos = None
                elif (s == 1 and c[i] >= pos["tgt"]) or (s == -1 and c[i] <= pos["tgt"]):
                    _close(pos, i, t, c[i], "TP", trades, cost)
                    pos = None
            if pos is not None and i - pos["i"] >= hold:
                _close(pos, i, t, c[i], "time", trades, cost)
                pos = None
        # ── zones learnt from this candle (used from the next one) ──
        if i >= 6:
            if h[i - 3] == h[i - 6:i + 1].max():
                ph.append(float(h[i - 3]))
            if l[i - 3] == l[i - 6:i + 1].min():
                pl.append(float(l[i - 3]))
        ph = [x for x in ph if not c[i] > x][-6:]
        pl = [x for x in pl if not c[i] < x][-6:]
        if i >= 2 and not np.isnan(A):
            if c[i - 2] < o[i - 2] and l[i] - h[i - 2] >= 0.25 * A and c[i - 1] > o[i - 1]:
                dB.append(float(l[i - 2]))
                dT.append(float(h[i - 2]))
            if c[i - 2] > o[i - 2] and l[i - 2] - h[i] >= 0.25 * A and c[i - 1] < o[i - 1]:
                sB.append(float(l[i - 2]))
                sT.append(float(h[i - 2]))
        keep = [k for k in range(len(dB)) if not c[i] < dB[k]][-6:]
        dB, dT = [dB[k] for k in keep], [dT[k] for k in keep]
        keep = [k for k in range(len(sB)) if not c[i] > sT[k]][-6:]
        sB, sT = [sB[k] for k in keep], [sT[k] for k in keep]

    last = n - 1
    A = float(atr[last]) if n and not np.isnan(atr[last]) else 0.0
    up = bool(n and e20[last] > e50[last] and de[last] == 1)
    dn = bool(n and e20[last] < e50[last] and de[last] == -1)
    zones = []
    born = int(t[max(0, last - 40)]) if n else 0
    for y in ph:
        zones.append({"side": "SELL", "top": y + 0.1 * A, "bottom": y - 0.1 * A, "method": "pb_swing",
                      "method_label": "4H swing high", "born": born, "level": y})
    for y in pl:
        zones.append({"side": "BUY", "top": y + 0.1 * A, "bottom": y - 0.1 * A, "method": "pb_swing",
                      "method_label": "4H swing low", "born": born, "level": y})
    for bot, top in zip(dB, dT):
        zones.append({"side": "BUY", "top": top, "bottom": bot, "method": "pb_obfvg", "method_label": "4H OB+FVG",
                      "born": born})
    for bot, top in zip(sB, sT):
        zones.append({"side": "SELL", "top": top, "bottom": bot, "method": "pb_obfvg", "method_label": "4H OB+FVG",
                      "born": born})
    # the levels for the candle that is forming now (the previous day / week)
    nxt = np.array([int(t[last]) + H4]) if n else np.array([0])
    npdh, npdl, _, _, _ = _prev_period(nxt, d1, "D")
    npwh, npwl = _prev_period(nxt, d1, "W")
    lines = []
    for v, lab, col in ((npdh[0], "prev day high", "#f47230"), (npdl[0], "prev day low", "#f47230"),
                        (npwh[0], "prev week high", "#6a4ce2"), (npwl[0], "prev week low", "#6a4ce2")):
        if not np.isnan(v):
            lines.append({"price": float(v), "title": lab, "color": col})
    if n and not np.isnan(e20[last]):
        lines.append({"price": float(e20[last]), "title": "EMA20 (4H)", "color": "#257de0", "style": 2})
    if n and not np.isnan(e50[last]):
        lines.append({"price": float(e50[last]), "title": "EMA50 (4H)", "color": "#f2a600", "style": 2})
    for k, z in enumerate(zones):
        z["key"] = f"pb:{z['method']}:{k}:{round(z['bottom'], 6)}"
        z["auto_id"] = None
        z["playbook"] = True
    open_trade = None
    if pos is not None:
        open_trade = {k: pos[k] for k in ("side", "entry", "stop", "tgt", "time", "be_done", "sl0")}
        open_trade["exit_by"] = int(t[pos["i"]] + H4 + hold * H4)
    return {"setup": st, "signals": signals, "trades": trades, "zones": zones, "lines": lines, "open": open_trade,
            "direction": "UP" if up else "DOWN" if dn else "mixed", "atr": A,
            "bar_close": int(t[last] + H4) if n else None}


# ── live: TradingView's candles from MT5's 1-hour bars ──────────────────────
def tv_candles(h1: pd.DataFrame, now: float | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """1-hour bars (t o h l c, UTC open times) -> TradingView's 4H and daily candles, closed ones only."""
    now = time.time() if now is None else now
    if h1 is None or not len(h1):
        empty = pd.DataFrame(columns=["t", "o", "h", "l", "c"])
        return empty, empty
    loc = pd.to_datetime(h1.t.values.astype(np.int64), unit="s", utc=True).tz_convert(TV_TZ)
    out = []
    for g, freq in ((H4, "4h"), (D1, "D")):
        key = loc.floor(freq, ambiguous=False, nonexistent="shift_forward").tz_convert("UTC")
        k = (key.asi8 // 10**9).astype(np.int64)
        x = h1.assign(k=k).groupby("k", sort=True).agg(o=("o", "first"), h=("h", "max"), l=("l", "min"), c=("c", "last"))
        x.index.name = "t"
        x = x.reset_index()
        if len(x) and _local_end(int(x.t.iloc[-1]), g) > now:     # the candle still forming
            x = x.iloc[:-1]
        out.append(x.reset_index(drop=True))
    return out[0], out[1]


def _local_end(t: int, g: int) -> int:
    """When a TV_TZ candle that opened at UTC epoch t closes: its local open + 4h / 1 day on the local clock (a
    candle over a clock change is 3 or 5 hours long, or a 23/25-hour day)."""
    a = pd.Timestamp(int(t) * 10**9, tz="UTC").tz_convert(TV_TZ).tz_localize(None)
    b = a + pd.Timedelta(4 if g == H4 else 24, unit="h")
    b = b.tz_localize(TV_TZ, ambiguous=False, nonexistent="shift_forward")
    return int(b.tz_convert("UTC").timestamp())


_cache: dict[str, tuple[int, dict]] = {}
_failed: dict[str, tuple[float, str]] = {}      # symbol -> (retry after, why): an index this server's MT5 lacks
FAIL_RETRY_S = 1800


async def scan(symbol: str, use_cache: bool = True) -> dict:
    """The script on this index now: run() on TradingView's candles, cached until the next 4H candle closes."""
    st = setup(symbol)
    if st is None:
        raise ValueError(f"no VOL PLAYBOOK setup for {symbol}")
    sym = st["symbol"]
    hit = _cache.get(sym)
    if use_cache and hit and time.time() < hit[0]:
        return hit[1]
    bad = _failed.get(sym)
    if use_cache and bad and time.time() < bad[0]:
        raise ValueError(bad[1])
    from backend.mt5.data_fetcher import DataFetcher
    try:
        df = await DataFetcher.get_historical_data(sym, "H1", count=H1_COUNT, _mt5_only=True)
    except Exception as e:                      # not offered on this account / no terminal: ask again in 30 min
        _failed[sym] = (time.time() + FAIL_RETRY_S, f"{sym}: no 1-hour bars on this server ({str(e)[:120]})")
        raise ValueError(_failed[sym][1]) from e
    h1 = pd.DataFrame({"t": df["time"].astype("int64"), "o": df["open"].astype(float), "h": df["high"].astype(float),
                       "l": df["low"].astype(float), "c": df["close"].astype(float)})
    h1 = h1.drop_duplicates("t").sort_values("t").reset_index(drop=True)
    h4, d1 = tv_candles(h1)
    if len(h4) < 80 or len(d1) < 25:
        _failed[sym] = (time.time() + FAIL_RETRY_S, f"not enough history for {sym} ({len(h4)} 4H candles)")
        raise ValueError(_failed[sym][1])
    _failed.pop(sym, None)
    import asyncio
    res = await asyncio.to_thread(run, sym, h4, d1, st)
    res["symbol"] = sym
    res["stats"] = stats(res["trades"])
    nxt = (res["bar_close"] or time.time()) + H4 + 45       # recompute just after the next candle closes
    _cache[sym] = (int(min(nxt, time.time() + H4)), res)
    return res


def _close(pos: dict, i: int, t, px: float, why: str, trades: list, cost: float) -> None:
    s = pos["s"]
    r = (s * (px - pos["entry"]) - cost) / pos["rr"] if pos["rr"] else 0.0
    trades.append({"side": pos["side"], "entry_time": pos["time"], "exit_time": int(t[i] + H4), "entry": pos["entry"],
                   "exit": float(px), "sl": pos["sl0"], "tp": pos["tgt"], "how": why, "r": round(float(r), 3),
                   "win": bool(s * (px - pos["entry"]) - cost > 0)})


def stats(trades: list[dict]) -> dict:
    if not trades:
        return {"trades": 0}
    rs = [x["r"] for x in trades]
    eq, peak, dd = 0.0, 0.0, 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    days = max(1.0, (trades[-1]["exit_time"] - trades[0]["entry_time"]) / 86400)
    return {"trades": len(trades), "win_rate": round(100 * sum(1 for x in trades if x["win"]) / len(trades), 1),
            "total_r": round(sum(rs), 2), "avg_r": round(sum(rs) / len(rs), 3), "max_dd_r": round(dd, 2),
            "per_week": round(len(trades) / days * 7, 2)}


def signal_payload(symbol: str, res: dict, sig: dict) -> dict:
    """A setup in the shape the Manual Trading page and the alerts use (the same keys as WICKWALL's)."""
    st = res["setup"]
    r = abs(sig["entry"] - sig["sl"])
    return {"strategy": "playbook", "time": sig["time"], "side": sig["side"], "grade": "PB", "entry": sig["entry"],
            "sl": sig["sl"], "tp1": sig["tp"], "tp2": sig["tp"], "tp2_r": round(st["tp_r"], 2) if st["tp_r"] > 0 else None,
            "confirmations": [st["name"]], "setup": st["name"], "hold_bars": st["hold"], "breakeven": st["be"],
            "exit_by": sig["time"] + st["hold"] * H4, "risk_price": r, "direction": res["direction"],
            "zone": {"method": "playbook", "method_label": "VOL PLAYBOOK v2", "top": max(sig["entry"], sig["sl"]),
                     "bottom": min(sig["entry"], sig["sl"])},
            "valid": bool(sig["valid"] and sig["taken"]), "skip_reasons": sig["skip_reasons"],
            "trend_with": True, "symbol": symbol}


def fmt_price(v: float) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "-"
    a = abs(v)
    return f"{v:,.2f}" if a >= 100 else f"{v:,.3f}" if a >= 1 else f"{v:.5f}"
