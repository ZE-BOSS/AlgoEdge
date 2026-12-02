"""
scripts/vs_strats.py - the five video strategies as signal generators for scripts/video_strats.py.
Each generator: gen(D, p, ctx) -> (signals, exit1, exit2). D = bars (vs_common.load), p = one parameter set,
ctx = extras (higher-timeframe bars, order-flow gate). All decisions use only bars that have closed.
"""
from __future__ import annotations

from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from vs_common import Sig, awesome, ema, htf_map, lwma, pivots, rsi, sma, stoch_rsi, structure_events, trend_state

ET = ZoneInfo("America/New_York")


def roll_max(x, n):
    return pd.Series(x).rolling(n).max().to_numpy()


def roll_min(x, n):
    return pd.Series(x).rolling(n).min().to_numpy()


def shift(x, k):
    out = np.full(len(x), np.nan)
    if k < len(x):
        out[k:] = x[:len(x) - k]
    return out


def ny_session_mask(D, a=time(9, 30), b=time(16, 0)):
    tt = pd.to_datetime(D["t"], unit="s", utc=True).tz_convert(ET)
    mins = tt.hour * 60 + tt.minute
    return np.asarray((tt.weekday < 5) & (mins >= a.hour * 60 + a.minute) & (mins < b.hour * 60 + b.minute))


# ===================================================================== 1. PalmBeachTraders ($10 -> $5k)
def s1_flag(D, p, ctx):
    """Bull/bear flag: a pole (P bars moving >= k ATR), a flag (3..F bars giving back <= r of the pole, not
    exceeding the pole's extreme), then a close beyond the flag. Entry on the breakout close (next open) or on the
    retest of the flag edge. Stop beyond the flag's far side. TP1 = flag height, TP2 = pole length (both measured
    from the breakout level, as in the video)."""
    o, h, l_, c, a = D["o"], D["h"], D["l"], D["c"], D["atr"]
    P, k, F, r = p["pole"], p["k"], p["flag"], p["retr"]
    N = len(c)
    taken = np.zeros(N, dtype=bool)
    sigs = []
    for f in range(3, F + 1):
        fh, fl = shift(roll_max(h, f), 1), shift(roll_min(l_, f), 1)
        ph, pl = shift(roll_max(h, P), f + 1), shift(roll_min(l_, P), f + 1)
        pc, po = shift(c, f + 1), shift(o, f + P)
        aa = shift(a, f + 1)
        plen = ph - pl
        for d in (1, -1):
            if d > 0:
                pole_ok = (pc - po) >= k * aa
                flag_ok = (fh <= ph + 0.1 * aa) & ((ph - fl) <= r * plen)
                brk = c > fh
            else:
                pole_ok = (po - pc) >= k * aa
                flag_ok = (fl >= pl - 0.1 * aa) & ((fh - pl) <= r * plen)
                brk = c < fl
            idx = np.where(pole_ok & flag_ok & brk & ~taken)[0]
            for i in idx:
                if np.isnan(fh[i]) or i + 1 >= N:
                    continue
                taken[i] = True
                lvl, far = (fh[i], fl[i]) if d > 0 else (fl[i], fh[i])
                height = abs(fh[i] - fl[i])
                tp1, tp2 = lvl + d * height, lvl + d * plen[i]
                if p["tp"] == "flag":
                    t1, t2, split = tp1, None, 1.0
                elif p["tp"] == "pole":
                    t1, t2, split = tp2, None, 1.0
                else:
                    t1, t2, split = (tp1, tp2, 0.5) if (tp2 - tp1) * d > 0 else (tp1, None, 1.0)
                sl = far - d * 0.1 * a[i]
                kind, px = ("market", 0.0) if p["entry"] == "break" else ("limit", lvl)
                sigs.append(Sig(i, d, kind, px, sl, t1, t2, split, p.get("be", False), expiry=12,
                                max_hold=p.get("hold", 200), tag="flag", gate=ctx.get("gate")))
    return sigs, None, None


def s1_qml(D, p, ctx):
    """Quasimodo: swing low L1, swing high H1, a LOWER low L2 (liquidity swept), then a close above H1 (break of
    structure). Entry: limit at the QM line (H1) or at 50% of the L2 -> break leg, or - 'confirm' - the first
    bullish candle that taps the QM line and closes back above it. Stop below L2. Mirror for sells."""
    h, l_, c, o, a = D["h"], D["l"], D["c"], D["o"], D["atr"]
    n = p["n"]
    sh, sl_ = pivots(h, l_, n)
    N = len(c)
    piv = []                                # confirmed pivots in time order: (known_at, idx, type, price)
    for i in range(N):
        if not np.isnan(sh[i]):
            piv.append((i + n, i, "H", sh[i]))
        if not np.isnan(sl_[i]):
            piv.append((i + n, i, "L", sl_[i]))
    piv.sort()
    sigs = []
    used = set()
    k = 0
    seq = []
    for i in range(N):
        while k < len(piv) and piv[k][0] <= i:
            seq.append(piv[k])
            k += 1
        if len(seq) < 3:
            continue
        x, y, z = seq[-3], seq[-2], seq[-1]
        for d in (1, -1):
            if d > 0 and (x[2], y[2], z[2]) == ("L", "H", "L") and z[3] < x[3] and c[i] > y[3] and y[1] not in used:
                qm, ext = y[3], z[3]
            elif d < 0 and (x[2], y[2], z[2]) == ("H", "L", "H") and z[3] > x[3] and c[i] < y[3] and y[1] not in used:
                qm, ext = y[3], z[3]
            else:
                continue
            used.add(y[1])
            stop = ext - d * 0.1 * a[i]
            if p["entry"] == "qml":
                sigs.append(Sig(i, d, "limit", qm, stop, expiry=p["exp"], tp_r=(p["tp"],), tag="qml", gate=ctx.get("gate")))
            elif p["entry"] == "fib50":
                top = h[z[1]:i + 1].max() if d > 0 else l_[z[1]:i + 1].min()
                lvl = top - d * 0.5 * abs(top - ext)
                sigs.append(Sig(i, d, "limit", lvl, stop, expiry=p["exp"], tp_r=(p["tp"],), tag="qml50", gate=ctx.get("gate")))
            else:
                for j in range(i + 1, min(i + 1 + p["exp"], N)):
                    if (d > 0 and l_[j] <= ext) or (d < 0 and h[j] >= ext):
                        break
                    if d > 0 and l_[j] <= qm and c[j] > o[j] and c[j] > qm:
                        sigs.append(Sig(j, d, "market", sl=stop, tp_r=(p["tp"],), tag="qmlc", gate=ctx.get("gate")))
                        break
                    if d < 0 and h[j] >= qm and c[j] < o[j] and c[j] < qm:
                        sigs.append(Sig(j, d, "market", sl=stop, tp_r=(p["tp"],), tag="qmlc", gate=ctx.get("gate")))
                        break
    return sigs, None, None


def s1_trendline(D, p, ctx):
    """Liquidity grab then trendline break: a falling line through the last two lower swing highs; price sweeps
    below the latest swing low, then CLOSES above the line -> buy at the next open, stop below the sweep low.
    Mirror for sells."""
    h, l_, c, a = D["h"], D["l"], D["c"], D["a"] if "a" in D else D["atr"]
    n = p["n"]
    sh, sl_ = pivots(h, l_, n)
    N = len(c)
    H, L = [], []
    sigs = []
    swept_lo = swept_hi = None
    for i in range(N):
        q = i - n
        if q >= 0:
            if not np.isnan(sh[q]):
                H.append((q, sh[q]))
                swept_hi = None
            if not np.isnan(sl_[q]):
                L.append((q, sl_[q]))
                swept_lo = None
        if len(H) >= 2 and len(L) >= 1:
            (i1, p1), (i2, p2) = H[-2], H[-1]
            if p2 < p1:                                      # falling highs -> bearish line
                if l_[i] < L[-1][1] and L[-1][0] > i2:
                    swept_lo = min(swept_lo or l_[i], l_[i])
                line = p2 + (p2 - p1) / (i2 - i1) * (i - i2)
                if swept_lo is not None and c[i] > line and c[i - 1] <= line + (p2 - p1) / (i2 - i1):
                    sigs.append(Sig(i, 1, "market", sl=swept_lo - 0.1 * a[i], tp_r=(p["tp"],), tag="tl", gate=ctx.get("gate")))
                    swept_lo = None
        if len(L) >= 2 and len(H) >= 1:
            (i1, p1), (i2, p2) = L[-2], L[-1]
            if p2 > p1:
                if h[i] > H[-1][1] and H[-1][0] > i2:
                    swept_hi = max(swept_hi or h[i], h[i])
                line = p2 + (p2 - p1) / (i2 - i1) * (i - i2)
                if swept_hi is not None and c[i] < line and c[i - 1] >= line + (p2 - p1) / (i2 - i1):
                    sigs.append(Sig(i, -1, "market", sl=swept_hi + 0.1 * a[i], tp_r=(p["tp"],), tag="tl", gate=ctx.get("gate")))
                    swept_hi = None
    return sigs, None, None


# =================================================================================== 2. Jude Umeano V75
def order_block(D, d, origin, brk, strict):
    """Last opposite candle at/just before the leg's origin, which must have left a fair value gap in the
    breaking leg (strict: the gap is the very next candle pair after it, i.e. the OB is candle 1 of the FVG)."""
    o, h, l_, c = D["o"], D["h"], D["l"], D["c"]
    ob = None
    for k in range(origin, max(origin - 6, 0), -1):
        if (d > 0 and c[k] < o[k]) or (d < 0 and c[k] > o[k]):
            ob = k
            break
    if ob is None:
        return None
    if ob + 2 > brk:
        return None                                  # the gap would only form after the break: not known yet
    rng = [ob + 2] if strict else range(ob + 2, brk + 1)
    for k in rng:
        if k >= len(c):
            break
        if (d > 0 and l_[k] > h[k - 2]) or (d < 0 and h[k] < l_[k - 2]):
            return ob
    return None


def s2_jude(D, p, ctx):
    """After each break of structure on the trading timeframe (optionally only in the 4H trend), a limit at the
    supply/demand zone that caused it (the OB with its FVG), stop beyond the zone, target p['tp'] R. If price
    never reaches the zone but retraces to the 70.5% fib of the leg, take it on a Stoch-RSI cross out of the
    overbought/oversold area instead (the video's second entry)."""
    h, l_, c, a = D["h"], D["l"], D["c"], D["atr"]
    N = len(c)
    ev = structure_events(D, p["n"])
    bias = ctx.get("htf_trend")
    K, Dd = stoch_rsi(c)
    sigs = []
    for i, d, piv, origin in ev:
        if bias is not None and p.get("htf") and bias[i] != d:
            continue
        ob = order_block(D, d, origin, i, p.get("strict", False))
        if ob is None:
            continue
        zt, zb = h[ob], l_[ob]
        edge = zt if d > 0 else zb                    # first touch of the zone
        mid = (zt + zb) / 2
        px = edge if p["entry"] == "edge" else mid
        stop = (zb - 0.1 * a[i]) if d > 0 else (zt + 0.1 * a[i])
        sigs.append(Sig(i, d, "limit", px, stop, expiry=p["exp"], tp_r=(p["tp"],), tag="zone", gate=ctx.get("gate")))
        if p.get("fib"):
            o_ext = l_[origin] if d > 0 else h[origin]
            for j in range(i + 1, min(i + 1 + p["exp"], N)):
                if (d > 0 and l_[j] <= edge) or (d < 0 and h[j] >= edge):
                    break                                       # zone reached: the zone order handles it
                top = h[i:j + 1].max() if d > 0 else l_[i:j + 1].min()
                f705 = top - d * 0.705 * abs(top - o_ext)
                touched = (l_[j] <= f705) if d > 0 else (h[j] >= f705)
                cross = (K[j - 1] < Dd[j - 1] and K[j] > Dd[j] and K[j - 1] < 20) if d > 0 else \
                        (K[j - 1] > Dd[j - 1] and K[j] < Dd[j] and K[j - 1] > 80)
                if touched and cross:
                    sigs.append(Sig(j, d, "market", sl=o_ext - d * 0.1 * a[j], tp_r=(p["tp"],), tag="fib705", gate=ctx.get("gate")))
                    break
    return sigs, None, None


# ================================================================================ 3. "Zero Loss" V75
def s3_zeroloss(D, p, ctx):
    """LWMA(10) of price (black), LWMA(10) of RSI(1) shifted one bar (blue), Awesome Oscillator.
    Buy: blue <= 10 and AO at the bottom of its recent range within the last w bars, then a candle closes back
    above the black LWMA. TP1 when blue reaches 50, TP2 when it reaches 90 (exits at that bar's close).
    The video gives no stop: 'swing' = beyond the last 10 bars' extreme, 'atrK' = K x ATR from the fill."""
    h, l_, c, a = D["h"], D["l"], D["c"], D["atr"]
    N = len(c)
    black = lwma(c, 10)
    blue = shift(lwma(rsi(c, 1), 10), 1)
    ao = awesome(D)
    lo, hi = roll_min(ao, 100), roll_max(ao, 100)
    with np.errstate(divide="ignore", invalid="ignore"):
        aop = np.where(hi > lo, (ao - lo) / (hi - lo) * 100, 50.0)
    w = p["w"]
    blue_lo = roll_min(np.nan_to_num(blue, nan=50), w)
    blue_hi = roll_max(np.nan_to_num(blue, nan=50), w)
    aop_lo = roll_min(np.nan_to_num(aop, nan=50), w)
    aop_hi = roll_max(np.nan_to_num(aop, nan=50), w)
    up = (c > black) & (shift(c, 1) <= shift(black, 1))
    dn = (c < black) & (shift(c, 1) >= shift(black, 1))
    q = p["ao"]
    buy = up & (blue_lo <= p["lvl"]) & ((aop_lo <= q) if q < 100 else True)
    sell = dn & (blue_hi >= 100 - p["lvl"]) & ((aop_hi >= 100 - q) if q < 100 else True)
    sigs = []
    for i in np.where(buy | sell)[0]:
        if i < 120 or i + 1 >= N:
            continue
        d = 1 if buy[i] else -1
        kw = dict(tag="zl", gate=ctx.get("gate"), max_hold=p.get("hold", 200), split=0.5, be=p.get("be", False))
        if p["sl"] == "swing":
            st = (l_[i - 9:i + 1].min() - 0.1 * a[i]) if d > 0 else (h[i - 9:i + 1].max() + 0.1 * a[i])
            s = Sig(i, d, "market", sl=st, **kw)
        else:
            s = Sig(i, d, "market", sl_from_fill=float(p["sl"][3:]) * a[i], **kw)
        if p["tp"].startswith("r"):
            s.tp_r = (float(p["tp"][1:]),)
            s.split = 1.0
        sigs.append(s)
    b = np.nan_to_num(blue, nan=50)
    if p["tp"] == "ind":
        return sigs, (b >= 50, b <= 50), (b >= 90, b <= 10)
    if p["tp"] == "ind50":
        return sigs, (b >= 50, b <= 50), None
    if p["tp"] == "ind90":                               # everything out when blue reaches 90 (10 for sells)
        return sigs, (b >= 90, b <= 10), None
    return sigs, None, None


# =========================================================================== 4. HCNFX SMC (gold)
def s4_smc(D, p, ctx):
    """Higher-timeframe structure gives the side; on the entry timeframe, after a break of structure that way,
    a limit at the order block that broke it - which must have left a fair value gap - and (variant) only after
    a liquidity sweep: a fresh internal swing formed after the break is taken out before/as price taps the OB.
    Stop beyond the OB. Target p['tp'] R, or 'swing' = back to the high/low the break made."""
    h, l_, c, a = D["h"], D["l"], D["c"], D["atr"]
    N = len(c)
    bias = ctx.get("htf_trend")
    ev = structure_events(D, p["n"])
    ish, isl = pivots(h, l_, 2)
    sigs = []
    for i, d, piv, origin in ev:
        if bias is not None and bias[i] != d:
            continue
        ob = order_block(D, d, origin, i, p.get("strict", True))
        if ob is None:
            continue
        zt, zb = h[ob], l_[ob]
        edge = zt if d > 0 else zb
        stop = (zb - 0.1 * a[i]) if d > 0 else (zt + 0.1 * a[i])
        if p.get("liq"):
            internal = None
            swept = False
            entry_j = None
            for j in range(i + 1, min(i + 1 + p["exp"], N)):
                q = j - 2
                if q > i:
                    if d > 0 and not np.isnan(isl[q]) and isl[q] > edge:
                        internal = isl[q] if internal is None else max(internal, isl[q])
                    if d < 0 and not np.isnan(ish[q]) and ish[q] < edge:
                        internal = ish[q] if internal is None else min(internal, ish[q])
                if internal is not None and ((d > 0 and l_[j] < internal) or (d < 0 and h[j] > internal)):
                    swept = True
                if (d > 0 and l_[j] <= zb - 0.1 * a[i]) or (d < 0 and h[j] >= zt + 0.1 * a[i]):
                    break
                if swept:
                    entry_j = j                  # known at this bar's close; the limit works from the next bar
                    break
            if entry_j is None:
                continue
            start = entry_j
        else:
            start = i
        if p["tp"] == "swing":
            top = h[i] if d > 0 else l_[i]
            sigs.append(Sig(start, d, "limit", edge, stop, tp1=top, expiry=p["exp"], tag="ob", gate=ctx.get("gate")))
        else:
            sigs.append(Sig(start, d, "limit", edge, stop, expiry=p["exp"], tp_r=(p["tp"],), tag="ob", gate=ctx.get("gate")))
    return sigs, None, None


# =============================================================== 5. Malyarovich 9 EMA / 20 SMA / 200 SMA
def s5_ma(D, p, ctx):
    """Trend pullback: 9 EMA above a rising 20 SMA whose slope is neither flat nor too steep; the bar dips into
    the 9/20 zone and closes above the 20 SMA showing support (bullish close or a bottoming tail) -> buy stop
    above that bar, stop below it. Skip when the trend was over-extended (price > X ATR from the 20 SMA in the
    last 20 bars) and when a 200 SMA sits just above (resistance). Base breakout variant: a tight base resting on
    the 20 SMA, entered on the close above it. Exit at p['tp'] R or, 'trail', when price closes back through the
    20 SMA."""
    o, h, l_, c, a = D["o"], D["h"], D["l"], D["c"], D["atr"]
    N = len(c)
    e9, s20, s200 = ema(c, 9), sma(c, 20), sma(c, 200)
    slope = (s20 - shift(s20, 5)) / a
    ext = np.abs(c - s20) / a
    ext_mx = roll_max(np.nan_to_num(ext), 20)
    sess = ctx.get("session")
    sigs = []
    for i in range(210, N - 1):
        if sess is not None and not sess[i]:
            continue
        if np.isnan(s20[i]) or np.isnan(slope[i]):
            continue
        for d in (1, -1):
            sl_ok = p["smin"] <= slope[i] * d <= p["smax"]
            if not sl_ok or (e9[i] - s20[i]) * d <= 0:
                continue
            if p.get("ext") and ext_mx[i - 1] > p["ext"]:
                continue
            rng = h[i] - l_[i]
            if rng <= 0:
                continue
            if p["setup"] == "pullback":
                dip = (l_[i] <= e9[i] and c[i] > s20[i]) if d > 0 else (h[i] >= e9[i] and c[i] < s20[i])
                tail = ((min(o[i], c[i]) - l_[i]) / rng >= 0.4 or c[i] > o[i]) if d > 0 else \
                       ((h[i] - max(o[i], c[i])) / rng >= 0.4 or c[i] < o[i])
                if not (dip and tail):
                    continue
                px = h[i] if d > 0 else l_[i]
                stop = (l_[i] - 0.05 * a[i]) if d > 0 else (h[i] + 0.05 * a[i])
                kind = "stop"
            else:                                               # base breakout
                b = p.get("base", 8)
                bh, bl = h[i - b:i].max(), l_[i - b:i].min()
                if bh - bl > p.get("bw", 1.5) * a[i]:
                    continue
                rests = (bl >= s20[i] - 0.3 * a[i] and bl <= s20[i] + 0.5 * a[i]) if d > 0 else \
                        (bh <= s20[i] + 0.3 * a[i] and bh >= s20[i] - 0.5 * a[i])
                brk = c[i] > bh if d > 0 else c[i] < bl
                if not (rests and brk):
                    continue
                px, stop, kind = 0.0, (bl - 0.05 * a[i]) if d > 0 else (bh + 0.05 * a[i]), "market"
            if p.get("ma200") and not np.isnan(s200[i]):
                room = (s200[i] - c[i]) * d
                if 0 < room < 1.5 * abs(c[i] - stop):
                    continue
            tp = None if p["tp"] == "trail" else (float(p["tp"]),)
            sigs.append(Sig(i, d, kind, px, stop, expiry=2, tp_r=tp, max_hold=p.get("hold", 300), tag=p["setup"],
                            gate=ctx.get("gate")))
    if p["tp"] == "trail":
        return sigs, (c < s20, c > s20), None
    return sigs, None, None


STRATS = {
    "1a PalmBeach flag breakout/retest": s1_flag,
    "1b PalmBeach quasimodo (QML)": s1_qml,
    "1c PalmBeach liquidity grab + trendline break": s1_trendline,
    "2 Jude V75 BOS + supply/demand zone (+70.5% fib/StochRSI)": s2_jude,
    "3 Zero-Loss V75 LWMA/RSI(1)/AO": s3_zeroloss,
    "4 HCNFX SMC order block + FVG + liquidity": s4_smc,
    "5 Malyarovich 9EMA/20SMA/200SMA": s5_ma,
}
