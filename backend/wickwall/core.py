"""
backend/wickwall/core.py - WICKWALL v2: zones, confirmations, events and the trade simulator.

This is the research code that produced the WICKWALL v2 report (Dec 2026), moved here unchanged in logic so the
live signals, the manual-trade levels and the backtest are one implementation. Frames are pandas DataFrames with
columns t (bar OPEN time, epoch seconds UTC), o, h, l, c - see live.to_frame() for the MT5 conversion.

Zone methods
    build_zones      single strong reaction ("first reaction") pivots;  piv_zones adds flip + expiry + max touches
    cluster_zones    2+ strong reactions within half an ATR (both-sided)
    pdw_zones        previous day / previous week high and low (both-sided, one day / one week)
Confirmations: candle_patterns (15m and 5m), chart_patterns (double/triple top-bottom, head & shoulders), wedge,
and the 15m sweep-and-reclaim, all evaluated in gen_events.
Trades: entry_point (e0 / n5 / n15), sim (half off at TP1, breakeven, runner to the next zone), portfolio.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

def atr(df, n=14):
    h, l, c = df.h.values, df.l.values, df.c.values
    pc = np.r_[c[0], c[:-1]]
    tr = np.maximum(h-l, np.maximum(abs(h-pc), abs(l-pc)))
    return pd.Series(tr).ewm(alpha=1/n, adjust=False).mean().values

@dataclass
class Zone:
    side: str          # 'S' supply (sell) / 'D' demand (buy)
    top: float
    bot: float
    born: int          # epoch when it becomes known
    tf: str
    origin: int        # pivot candle epoch
    strength: float    # reaction size in ATRs
    touches: int = 0
    dead: int = 0      # epoch when invalidated (0 = alive)
    last_touch: int = 0


def build_zones(df, g, tf, L=3, R=3, k=3.0, look=24, wmin=0.15, wmax=0.8):
    """Swing pivots followed by a strong move (>= k ATR within `look` bars)."""
    a = atr(df); h, l, o, c, t = df.h.values, df.l.values, df.o.values, df.c.values, df.t.values
    zs = []
    n = len(df)
    for i in range(L, n-R):
        A = a[i]
        if A <= 0: continue
        if h[i] == h[i-L:i+R+1].max():
            # strong reaction down
            j_hit = None; lo = np.inf
            for j in range(i+1, min(n, i+1+look)):
                if h[j] > h[i]: break
                lo = min(lo, l[j])
                if h[i]-lo >= k*A: j_hit = j; break
            if j_hit is not None:
                top = h[i]; body = max(o[i], c[i])
                bot = min(body, top - wmin*A); bot = max(bot, top - wmax*A)
                born = t[max(i+R, j_hit)] + g
                zs.append(Zone('S', top, bot, born, tf, t[i], (h[i]-lo)/A))
        if l[i] == l[i-L:i+R+1].min():
            j_hit = None; hi = -np.inf
            for j in range(i+1, min(n, i+1+look)):
                if l[j] < l[i]: break
                hi = max(hi, h[j])
                if hi-l[i] >= k*A: j_hit = j; break
            if j_hit is not None:
                bot = l[i]; body = min(o[i], c[i])
                top = max(body, bot + wmin*A); top = min(top, bot + wmax*A)
                born = t[max(i+R, j_hit)] + g
                zs.append(Zone('D', top, bot, born, tf, t[i], (hi-l[i])/A))
    return zs


def cluster_zones(df, g, tf, L=2, R=2, band=0.5, minhits=2, height=0.6, age=60*86400, minreact=1.5, look=12):
    h,l,c,t=df.h.values,df.l.values,df.c.values,df.t.values; a=atr(df); n=len(df)
    piv=[]  # (confirm_time, price, atr)
    for i in range(L,n-R):
        if h[i]==h[i-L:i+R+1].max():
            mv=h[i]-l[i+1:i+1+look].min() if i+1<n else 0
            if mv>=minreact*a[i]: piv.append((t[i+R]+g, h[i], a[i], t[i]))
        if l[i]==l[i-L:i+R+1].min():
            mv=h[i+1:i+1+look].max()-l[i] if i+1<n else 0
            if mv>=minreact*a[i]: piv.append((t[i+R]+g, l[i], a[i], t[i]))
    piv.sort()
    zones=[]; made=[]
    for k,(tc,px,A,t0) in enumerate(piv):
        prev=[q for q in piv[:k] if tc-q[0]<=age and abs(q[1]-px)<=band*A]
        if len(prev)+1>=minhits:
            mid=np.mean([q[1] for q in prev]+[px])
            if any(abs(mid-m)<=band*A and tc-bt<age/2 for m,bt in made): continue
            made.append((mid,tc))
            for side in 'SD':
                z=Zone(side,mid+height*A/2,mid-height*A/2,tc,tf,t0,len(prev)+1); z.age=age; zones.append(z)
    return zones


def piv_zones(df, g, tf, L, R, k, look, age, flip=True, maxt=3):
    zs=build_zones(df, g, tf, L=L, R=R, k=k, look=look)
    for z in zs: z.age=age; z.flip=flip; z.maxt=maxt
    return zs



def pdw_zones(d1, d4, kind='both', hfrac=0.3):
    """Previous-day and previous-week high/low as two-sided zones valid for the next day / week."""
    a4 = atr(d4); t4 = d4.t.values
    out = []
    def A_at(ts):
        i = max(0, np.searchsorted(t4, ts) - 1); return a4[i]
    if kind in ('both', 'day'):
        for i in range(len(d1)-1):
            ts = int(d1.t.values[i]) + 86400; A = A_at(ts)
            for lvl in (d1.h.values[i], d1.l.values[i]):
                for side in 'SD':
                    z = Zone(side, lvl + hfrac*A/2, lvl - hfrac*A/2, ts, 'pd', int(d1.t.values[i]), 1); z.age = 86400; z.maxt = 2; out.append(z)
    if kind in ('both', 'week'):
        w = d1.assign(wk=pd.to_datetime(d1.t, unit='s').dt.to_period('W')).groupby('wk').agg(h=('h', 'max'), l=('l', 'min'), t=('t', 'max'))
        for r in w.itertuples():
            ts = int(r.t) + 2*86400; A = A_at(ts)
            for lvl in (r.h, r.l):
                for side in 'SD':
                    z = Zone(side, lvl + hfrac*A/2, lvl - hfrac*A/2, ts, 'pw', int(r.t), 1); z.age = 6*86400; z.maxt = 2; out.append(z)
    return out


def swings(h, l, k=2):
    n = len(h); sh = np.zeros(n, bool); sl = np.zeros(n, bool)
    for i in range(k, n-k):
        if h[i] >= h[i-k:i+k+1].max(): sh[i] = True
        if l[i] <= l[i-k:i+k+1].min(): sl[i] = True
    return sh, sl

def chart_patterns(h, l, c, i, s, zlo, zhi, A, sh, sl, maxsep=36, tol=0.3):
    """Patterns completing at bar i (neckline break on close). s=-1 tops, s=+1 bottoms.
    Returns set of names + pattern extreme."""
    out = set(); ext = None
    lo = max(2, i-maxsep)
    if s == -1:
        pts = [k for k in range(lo, i-1) if sh[k] and zlo <= h[k] <= zhi]
        if len(pts) >= 2:
            k2 = pts[-1]
            if h[k2:i+1].max() <= h[k2] + 0.05*A:
                for k1 in reversed(pts[:-1]):
                    if k2-k1 < 3: continue
                    neck = l[k1:k2+1].min()
                    if c[i] < neck <= c[i-1]:
                        if abs(h[k1]-h[k2]) <= tol*A:
                            out.add('dbl'); ext = max(h[k1], h[k2])
                            # triple
                            k0s = [k for k in pts if k < k1-2 and abs(h[k]-h[k1]) <= tol*A]
                            if k0s: out.add('tpl')
                        # head & shoulders: k0 < k1 (head) > k2, shoulders similar
                        k0s = [k for k in pts if k < k1-2]
                        if k0s:
                            k0 = k0s[-1]
                            if h[k1] > h[k0] and h[k1] > h[k2] and abs(h[k0]-h[k2]) <= 0.5*A:
                                n2 = min(l[k0:k1+1].min(), l[k1:k2+1].min())
                                if c[i] < max(l[k0:k1+1].min(), l[k1:k2+1].min()):
                                    out.add('hs'); ext = h[k1]
                        break
    else:
        pts = [k for k in range(lo, i-1) if sl[k] and zlo <= l[k] <= zhi]
        if len(pts) >= 2:
            k2 = pts[-1]
            if l[k2:i+1].min() >= l[k2] - 0.05*A:
                for k1 in reversed(pts[:-1]):
                    if k2-k1 < 3: continue
                    neck = h[k1:k2+1].max()
                    if c[i] > neck >= c[i-1]:
                        if abs(l[k1]-l[k2]) <= tol*A:
                            out.add('dbl'); ext = min(l[k1], l[k2])
                            k0s = [k for k in pts if k < k1-2 and abs(l[k]-l[k1]) <= tol*A]
                            if k0s: out.add('tpl')
                        k0s = [k for k in pts if k < k1-2]
                        if k0s:
                            k0 = k0s[-1]
                            if l[k1] < l[k0] and l[k1] < l[k2] and abs(l[k0]-l[k2]) <= 0.5*A:
                                if c[i] > min(h[k0:k1+1].max(), h[k1:k2+1].max()):
                                    out.add('hs'); ext = l[k1]
                        break
    return out, ext


def wedge(h, l, c, i, s, zlo, zhi, A, sh, sl, look=48):
    """Rising wedge at supply (s=-1) / falling wedge at demand (s=+1): 3 rising (falling) swing highs and lows,
    converging, last swing inside zone band, close breaks the lower (upper) trendline."""
    lo = max(2, i-look)
    H = [k for k in range(lo, i-1) if sh[k]][-3:]; L = [k for k in range(lo, i-1) if sl[k]][-3:]
    if len(H) < 3 or len(L) < 3: return False
    if s == -1:
        if not (h[H[0]] < h[H[1]] < h[H[2]] and l[L[0]] < l[L[1]] < l[L[2]]): return False
        if not (zlo <= h[H[2]] <= zhi): return False
        sh_ = (h[H[2]]-h[H[0]])/(H[2]-H[0]); sl_ = (l[L[2]]-l[L[0]])/(L[2]-L[0])
        if not (sl_ > sh_ > 0): return False
        line = l[L[2]] + sl_*(i-L[2])
        return c[i] < line <= c[i-1] + sl_
    else:
        if not (h[H[0]] > h[H[1]] > h[H[2]] and l[L[0]] > l[L[1]] > l[L[2]]): return False
        if not (zlo <= l[L[2]] <= zhi): return False
        sh_ = (h[H[2]]-h[H[0]])/(H[2]-H[0]); sl_ = (l[L[2]]-l[L[0]])/(L[2]-L[0])
        if not (sh_ < sl_ < 0): return False
        line = h[H[2]] + sh_*(i-H[2])
        return c[i] > line >= c[i-1] + sh_

def candle_patterns(o, h, l, c, i, s, A):
    """Reversal candles completing at bar i in direction s (+1 bullish reversal, -1 bearish)."""
    out = set()
    rng = h[i]-l[i]
    if rng <= 0: return out
    body = abs(c[i]-o[i]); up = h[i]-max(o[i], c[i]); dn = min(o[i], c[i])-l[i]
    if s == -1:
        if up >= 0.5*rng: out.add('wick')
        if up >= 0.6*rng and body <= 0.3*rng and c[i] <= l[i]+0.4*rng: out.add('pin')
        if c[i] < o[i] and c[i-1] > o[i-1] and c[i] <= o[i-1] and o[i] >= c[i-1] and body > abs(c[i-1]-o[i-1]): out.add('engulf')
        if c[i-2] > o[i-2] and abs(c[i-1]-o[i-1]) <= 0.35*(h[i-1]-l[i-1]+1e-9) and c[i] < o[i] and c[i] < (o[i-2]+c[i-2])/2: out.add('star')
        if abs(h[i]-h[i-1]) <= 0.1*A and c[i-1] > o[i-1] and c[i] < o[i]: out.add('tweezer')
        if h[i-1] <= h[i-2] and l[i-1] >= l[i-2] and c[i] < l[i-2]: out.add('ibreak')
        if c[i] < o[i] and body >= 0.7*rng and rng >= 1.0*A: out.add('momo')
        if c[i-1] > o[i-1] and c[i] < o[i] and max(o[i],c[i]) <= c[i-1] and min(o[i],c[i]) >= o[i-1] and body < 0.6*abs(c[i-1]-o[i-1]): out.add('harami')
        if c[i-1] > o[i-1] and abs(c[i-1]-o[i-1]) >= 0.5*A and o[i] >= c[i-1] and c[i] < (o[i-1]+c[i-1])/2 and c[i] > o[i-1]: out.add('darkcloud')
        if body <= 0.1*rng and rng >= 0.5*A: out.add('doji')
        if dn >= 0.6*rng and body <= 0.3*rng and h[i] >= h[i-3:i].max(): out.add('hangman')
        if all(c[k] < o[k] and abs(c[k]-o[k]) >= 0.5*(h[k]-l[k]) for k in (i-2, i-1, i)) and c[i] < c[i-1] < c[i-2]: out.add('3crows')
        if c[i-2] > o[i-2] and c[i-1] < o[i-1] and max(o[i-1],c[i-1]) <= c[i-2] and c[i] < o[i] and c[i] < o[i-2]: out.add('3inside')
        if c[i-2] > o[i-2] and c[i-1] < o[i-1] and c[i-1] <= o[i-2] and o[i-1] >= c[i-2] and c[i] < c[i-1]: out.add('3outside')
    else:
        if dn >= 0.5*rng: out.add('wick')
        if dn >= 0.6*rng and body <= 0.3*rng and c[i] >= h[i]-0.4*rng: out.add('pin')
        if c[i] > o[i] and c[i-1] < o[i-1] and c[i] >= o[i-1] and o[i] <= c[i-1] and body > abs(c[i-1]-o[i-1]): out.add('engulf')
        if c[i-2] < o[i-2] and abs(c[i-1]-o[i-1]) <= 0.35*(h[i-1]-l[i-1]+1e-9) and c[i] > o[i] and c[i] > (o[i-2]+c[i-2])/2: out.add('star')
        if abs(l[i]-l[i-1]) <= 0.1*A and c[i-1] < o[i-1] and c[i] > o[i]: out.add('tweezer')
        if h[i-1] <= h[i-2] and l[i-1] >= l[i-2] and c[i] > h[i-2]: out.add('ibreak')
        if c[i] > o[i] and body >= 0.7*rng and rng >= 1.0*A: out.add('momo')
        if c[i-1] < o[i-1] and c[i] > o[i] and max(o[i],c[i]) <= o[i-1] and min(o[i],c[i]) >= c[i-1] and body < 0.6*abs(c[i-1]-o[i-1]): out.add('harami')
        if c[i-1] < o[i-1] and abs(c[i-1]-o[i-1]) >= 0.5*A and o[i] <= c[i-1] and c[i] > (o[i-1]+c[i-1])/2 and c[i] < o[i-1]: out.add('darkcloud')
        if body <= 0.1*rng and rng >= 0.5*A: out.add('doji')
        if up >= 0.6*rng and body <= 0.3*rng and l[i] <= l[i-3:i].min(): out.add('hangman')
        if all(c[k] > o[k] and abs(c[k]-o[k]) >= 0.5*(h[k]-l[k]) for k in (i-2, i-1, i)) and c[i] > c[i-1] > c[i-2]: out.add('3crows')
        if c[i-2] < o[i-2] and c[i-1] > o[i-1] and min(o[i-1],c[i-1]) >= c[i-2] and c[i] > o[i] and c[i] > o[i-2]: out.add('3inside')
        if c[i-2] < o[i-2] and c[i-1] > o[i-1] and c[i-1] >= o[i-2] and o[i-1] <= c[i-2] and c[i] > c[i-1]: out.add('3outside')
    return out

ALLPAT = ['wick','pin','engulf','star','tweezer','ibreak','momo','dbl','tpl','hs','sweep']

def gen_events(sym, d, zcfg, extra=None, cont=False):
    m5, m15, h4, d1 = d[300], d[900], d[14400], d[86400]
    a15 = atr(m15); a4 = atr(h4)
    zones = []
    for tf, g, L, R, k, look, age in zcfg:
        df = d[g]
        zs = build_zones(df, g, tf, L=L, R=R, k=k, look=look)
        for z in zs: z.age = age
        zones += zs
    if extra: zones += extra
    zones.sort(key=lambda z: z.born)
    o5, h5, l5, c5, t5 = m5.o.values, m5.h.values, m5.l.values, m5.c.values, m5.t.values
    o15, h15, l15, c15, t15 = m15.o.values, m15.h.values, m15.l.values, m15.c.values, m15.t.values
    sh5, sl5 = swings(h5, l5, 2); sh15, sl15 = swings(h15, l15, 2)
    # HTF context
    e4 = h4.c.ewm(span=50).mean().values; d1e = d1.c.ewm(span=20).mean().values
    def htf(tc):
        i = np.searchsorted(h4.t.values + 14400, tc, side='right') - 1
        j = np.searchsorted(d1.t.values + 86400, tc, side='right') - 1
        tr4 = np.sign(h4.c.values[i] - e4[i]) if i >= 0 else 0
        trd = np.sign(d1.c.values[j] - d1e[j]) if j >= 0 else 0
        return tr4, trd
    # map 5m bar -> index of last closed 15m bar
    j15 = np.searchsorted(t15 + 900, t5 + 300, side='right') - 1
    events = []
    active = []; zi = 0
    last_evt = {}
    for i in range(30, len(t5)):
        tc = t5[i] + 300
        j = j15[i]
        if j < 30: continue
        A = a15[j]
        while zi < len(zones) and zones[zi].born <= tc:
            active.append(zones[zi]); zi += 1
        is15 = (t15[j] + 900 == tc)
        if is15:
            keep = []
            for z in active:
                if tc - z.born > z.age: continue
                if getattr(z, 'maxt', 99) and z.touches >= getattr(z, 'maxt', 99): continue
                broke = (z.side == 'S' and c15[j] > z.top + 0.5*A) or (z.side == 'D' and c15[j] < z.bot - 0.5*A)
                if broke:
                    if getattr(z, 'flip', False):
                        nz = Zone('D' if z.side == 'S' else 'S', z.top, z.bot, tc, z.tf + 'F', z.origin, z.strength)
                        nz.age = z.age; nz.flip = False; nz.maxt = getattr(z, 'maxt', 99); keep.append(nz)
                    continue
                keep.append(z)
            active = keep
        for z in active:
            s = -1 if z.side == 'S' else 1
            if s == -1 and c5[i-12] > z.top: continue      # must approach supply from below
            if s == 1 and c5[i-12] < z.bot: continue       # must approach demand from above
            zlo, zhi = (z.bot, z.top + 0.75*A) if s == -1 else (z.bot - 0.75*A, z.top)
            pats = set(); ext = None; tf = None
            # 5m chart patterns
            cp, cext = chart_patterns(h5, l5, c5, i, s, zlo, zhi, A, sh5, sl5)
            if cp: pats |= {p+'5' for p in cp}; ext = cext; tf = '5'
            if wedge(h5, l5, c5, i, s, zlo, zhi, A, sh5, sl5): pats.add('wedge5'); tf = tf or '5'
            # 5m candles at zone
            touched5 = (h5[i-2:i+1].max() >= z.bot) if s == -1 else (l5[i-2:i+1].min() <= z.top)
            inside5 = (c5[i] <= z.top + 0.25*A) if s == -1 else (c5[i] >= z.bot - 0.25*A)
            if touched5 and inside5:
                cd = candle_patterns(o5, h5, l5, c5, i, s, A)
                cd.discard('momo')
                if cd:
                    pats |= {p+'5' for p in cd}; tf = tf or '5'
            if is15:
                touched = (h15[j] >= z.bot) if s == -1 else (l15[j] <= z.top)
                inside = (c15[j] <= z.top) if s == -1 else (c15[j] >= z.bot)
                if touched and inside:
                    cd = candle_patterns(o15, h15, l15, c15, j, s, A)
                    if cd: pats |= {p+'15' for p in cd}; tf = '15'
                    if s == -1 and h15[j] > z.top and c15[j] < z.top: pats.add('sweep15')
                    if s == 1 and l15[j] < z.bot and c15[j] > z.bot: pats.add('sweep15')
                cp, cext = chart_patterns(h15, l15, c15, j, s, zlo, zhi, A, sh15, sl15, maxsep=24)
                if cp: pats |= {p+'15' for p in cp}; ext = cext if cext is not None else ext; tf = '15'
                if wedge(h15, l15, c15, j, s, zlo, zhi, A, sh15, sl15, look=40): pats.add('wedge15'); tf = '15'
            if not pats: continue
            key = id(z)
            if tc - last_evt.get(key, -1e18) < 1800:  # one event per zone per 30 min
                continue
            last_evt[key] = tc
            z.touches += 1
            # extreme of the rejection (last 6 x 5m bars)
            hx = h5[max(0, i-5):i+1].max() if s == -1 else l5[max(0, i-5):i+1].min()
            if ext is None or (s == -1 and hx > ext) or (s == 1 and hx < ext): ext = hx
            bodyedge = (max(o15[j], c15[j]) if s == -1 else min(o15[j], c15[j])) if tf == '15' else (max(o5[i], c5[i]) if s == -1 else min(o5[i], c5[i]))
            tr4, trd = htf(tc)
            # next opposite zone
            nz = None
            for z2 in active:
                if s == 1 and z2.side == 'S' and z2.bot > c5[i]: nz = z2.bot if nz is None else min(nz, z2.bot)
                if s == -1 and z2.side == 'D' and z2.top < c5[i]: nz = z2.top if nz is None else max(nz, z2.top)
            events.append(dict(t=tc, i5=i, s=s, e=c5[i], ext=ext, body=bodyedge, A=A, ztf=z.tf, zstr=z.strength,
                               touch=z.touches, zage=(tc - z.born)/86400, pats=frozenset(pats), tr4=tr4, trd=trd,
                               nz=nz, ztop=z.top, zbot=z.bot, zorigin=z.origin, hr=(tc//3600) % 24, dow=pd.Timestamp(tc, unit='s').dayofweek))
    return events



def entry_point(ev, o, h, l, c, mode):
    """Returns (entry_index_of_bar_whose_close_is_entry, entry_price) or None.
    e0  = close of the confirmation bar
    n5  = next 5m candle must close in trade direction -> enter at its close
    n15 = next full 15m candle (3 x 5m) must close in trade direction -> enter at its close
    n15b= same, and that 15m candle's body >= 50% of its range (clear momentum)"""
    s, i0 = ev['s'], ev['i5']
    if mode == 'e0': return i0, c[i0]
    if mode == 'n5':
        k = i0 + 1
        if k >= len(c): return None
        ok = (c[k] > o[k]) if s == 1 else (c[k] < o[k])
        return (k, c[k]) if ok else None
    if mode in ('n15', 'n15b'):
        k = i0 + 3
        if k >= len(c): return None
        oo, cc = o[i0+1], c[k]; hh, ll = h[i0+1:k+1].max(), l[i0+1:k+1].min()
        ok = (cc > oo) if s == 1 else (cc < oo)
        if ok and mode == 'n15b': ok = abs(cc-oo) >= 0.5*max(hh-ll, 1e-9)
        return (k, cc) if ok else None
    raise ValueError(mode)

def sim(ev, m5, cost, entry='e0', p1=1.0, part=0.5, minz=1.5, maxz=10.0, tpmode='zone', buf=0.1, slmin=0.25, slmax=2.0, hold=576, arr=None, cut=0):
    o, h, l, c, t = arr if arr is not None else (m5.o.values, m5.h.values, m5.l.values, m5.c.values, m5.t.values)
    ep = entry_point(ev, o, h, l, c, entry)
    if ep is None: return None
    k0, e = ep
    s, A, ext = ev['s'], ev['A'], ev['ext']
    stop = ext - s*buf*A
    # stop already violated while waiting for the entry candle -> no trade
    if k0 > ev['i5']:
        seg_h, seg_l = h[ev['i5']+1:k0+1], l[ev['i5']+1:k0+1]
        if (s == -1 and seg_h.max() >= stop) or (s == 1 and seg_l.min() <= stop): return None
    r = s*(e-stop)
    if r < slmin*A: stop = e - s*slmin*A; r = slmin*A
    if r > slmax*A: return None
    r += cost/2
    nz = ev['nz']
    if tpmode == 'zone':
        if nz is None or (isinstance(nz, float) and np.isnan(nz)): return None
        Rz = s*(nz-e)/r
        if Rz < minz: return None
        tgt = e + s*min(Rz, maxz)*r
    else:
        tgt = e + s*tpmode*r          # fixed R target for the remainder
    t1 = e + s*p1*r
    st = k0+1; en = min(len(c), st+hold)
    if st >= en: return None
    if cut:   # early exit: if the next `cut` 5m bars (one 15m candle when cut=3) close against us and nothing was hit, leave at that close
        ke = k0 + cut
        if ke < len(c):
            sh_, sl_ = h[st:ke+1], l[st:ke+1]
            hit_sl = (sh_ >= stop).any() if s == -1 else (sl_ <= stop).any()
            hit_t1 = (sl_ <= t1).any() if s == -1 else (sh_ >= t1).any()
            against = (c[ke] > o[st]) if s == -1 else (c[ke] < o[st])
            if not hit_sl and not hit_t1 and against:
                return (s*(c[ke]-e)-cost)/r, 'C', int(t[ke])+300, k0
    hh, ll = h[st:en], l[st:en]
    def first(mask):
        idx = np.flatnonzero(mask); return idx[0] if len(idx) else 10**9
    a = first(hh >= stop) if s == -1 else first(ll <= stop)
    b1 = first(ll <= t1) if s == -1 else first(hh >= t1)
    b2 = first(ll <= tgt) if s == -1 else first(hh >= tgt)
    if part <= 0:   # single-target trade
        if a == b2 == 10**9:
            px = c[en-1]; R = (s*(px-e)-cost)/r; return R, ('T' if R < 0 else 'W'), int(t[en-1])+300, k0
        if a <= b2: return (s*(stop-e)-cost)/r, 'L', int(t[st+a])+300, k0
        return (s*(tgt-e)-cost)/r, 'W', int(t[st+b2])+300, k0
    if a <= b1:
        if a == 10**9:
            px = c[en-1]; R = (s*(px-e)-cost)/r; return R, 'T', int(t[en-1])+300, k0
        return (s*(stop-e)-cost)/r, 'L', int(t[st+a])+300, k0
    bank = part*(p1*r-cost)/r
    if b2 != 10**9 and b2 <= b1:   # same bar hits TP1 and TP2
        return bank + (1-part)*(s*(tgt-e)-cost)/r, 'W', int(t[st+b2])+300, k0
    be = e + s*cost
    after_h, after_l = hh[b1+1:], ll[b1+1:]
    cb = (first(after_h >= be) if s == -1 else first(after_l <= be))
    cb = cb + b1 + 1 if cb != 10**9 else 10**9
    if b2 != 10**9 and b2 <= cb: return bank + (1-part)*(s*(tgt-e)-cost)/r, 'W', int(t[st+b2])+300, k0
    if cb == 10**9:
        px = c[en-1]; return bank + (1-part)*(s*(px-e)-cost)/r, 'W', int(t[en-1])+300, k0
    return bank + (1-part)*(s*(be-e)-cost)/r, 'B', int(t[st+cb])+300, k0

def portfolio(events, m5, cost, select, daystop=2, **kw):
    """Sequential one-position account. `select(ev)` -> bool filter."""
    arr = (m5.o.values, m5.h.values, m5.l.values, m5.c.values, m5.t.values)
    out = []; busy = 0; dayloss = {}
    for ev in sorted(events, key=lambda e: e['t']):
        if ev['t'] < busy or not select(ev): continue
        day = ev['t']//86400
        if daystop and dayloss.get(day, 0) >= daystop: continue
        res = sim(ev, m5, cost, arr=arr, **kw)
        if res is None: continue
        R, how, xt, k0 = res
        out.append(dict(t=int(arr[4][k0])+300, R=R, how=how, x=xt, s=ev['s'], ztf=ev['ztf'], pats=ev['pats']))
        busy = xt
        if R < 0: dayloss[day] = dayloss.get(day, 0) + 1
    return out

