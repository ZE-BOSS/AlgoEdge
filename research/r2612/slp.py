"""SLP / 'MT' model from Mario Satomi's videos, made testable.
  bias TF B : direction of the last break of structure (close beyond the last confirmed swing, 2-bar pivots)
  POI  TF P : order block = last opposite candle before a leg that broke >= 2 earlier swing points ("double BOS")
  inducement: a minor swing on the entry TF formed after the POI and in front of it (price must sweep it to tap)
  entry TF E: after the tap, a market-structure shift (close beyond the last E swing) -> enter at that close;
              stop beyond the tap extreme + 0.1 ATR(E); target the next opposing P swing (unbroken) or fixed R."""
import numpy as np
from common import C, sim_path

def pivots(h, l, k=2):
    n = len(h); ph = np.zeros(n, bool); pl = np.zeros(n, bool)
    for i in range(k, n - k):
        if h[i] == h[i - k:i + k + 1].max(): ph[i] = True
        if l[i] == l[i - k:i + k + 1].min(): pl[i] = True
    return ph, pl

def bias_series(df, g, k=2):
    h, l, c, t = df.h.values, df.l.values, df.c.values, df.t.values
    ph, pl = pivots(h, l, k); n = len(c)
    out = np.zeros(n, int); bias = 0; lh = None; ll = None
    for i in range(n):
        j = i - k                              # pivot at j is confirmed at bar i
        if j >= 0 and ph[j]: lh = h[j]
        if j >= 0 and pl[j]: ll = l[j]
        if lh is not None and c[i] > lh: bias = 1; lh = None
        if ll is not None and c[i] < ll: bias = -1; ll = None
        out[i] = bias
    return t + g, out          # bias known at the close of bar i

def order_blocks(df, g, k=2, look=30, minbreaks=2, maxh=1.0):
    o, h, l, c, t = df.o.values, df.h.values, df.l.values, df.c.values, df.t.values
    A = C.atr(df); ph, pl = pivots(h, l, k); n = len(c)
    zs = []; used = set()
    for i in range(look + 2, n):
        # bullish leg ending at i: origin = lowest low in the last `look` bars
        a = i - look; lo_i = a + int(np.argmin(l[a:i + 1]))
        if lo_i < i - 1 and lo_i not in used:
            highs = [h[q] for q in range(max(0, lo_i - look), lo_i) if ph[q] and h[q] > l[lo_i]]
            broken = sum(1 for x in highs if c[i] > x and c[i - 1] <= max(highs))
            if len(highs) >= minbreaks and sum(1 for x in highs if c[i] > x) >= minbreaks and c[i - 1] <= sorted(highs)[minbreaks - 1] if highs else False:
                ob = next((q for q in range(lo_i, max(lo_i - 4, 0), -1) if c[q] < o[q]), lo_i)
                top = min(h[ob], l[ob] + maxh * A[ob]); zs.append(dict(side=1, top=top, bot=l[lo_i], born=int(t[i] + g), A=A[i], o=int(t[ob])))
                used.add(lo_i)
        hi_i = a + int(np.argmax(h[a:i + 1]))
        if hi_i < i - 1 and -hi_i - 1 not in used:
            lows = [l[q] for q in range(max(0, hi_i - look), hi_i) if pl[q] and l[q] < h[hi_i]]
            if len(lows) >= minbreaks and sum(1 for x in lows if c[i] < x) >= minbreaks and c[i - 1] >= sorted(lows, reverse=True)[minbreaks - 1]:
                ob = next((q for q in range(hi_i, max(hi_i - 4, 0), -1) if c[q] > o[q]), hi_i)
                bot = max(l[ob], h[ob] - maxh * A[ob]); zs.append(dict(side=-1, top=h[hi_i], bot=bot, born=int(t[i] + g), A=A[i], o=int(t[ob])))
                used.add(-hi_i - 1)
    return sorted(zs, key=lambda z: z['born'])

def signals(fr, B, P, E, k=2, age_bars=60, wait_bars=48, use_bias=True, need_idm=True, minbreaks=2):
    tb, bias = bias_series(fr[B], B, k)
    obs = order_blocks(fr[P], P, k, minbreaks=minbreaks)
    dfE = fr[E]; o, h, l, c, t = dfE.o.values, dfE.h.values, dfE.l.values, dfE.c.values, dfE.t.values
    AE = C.atr(dfE); ph, pl = pivots(h, l, k)
    dP = fr[P]; hP, lP, tP = dP.h.values, dP.l.values, dP.t.values; phP, plP = pivots(hP, lP, k)
    t5 = fr[300].t.values + 300
    act = []; zi = 0; sig = []
    last_ph = None; last_pl = None; lows_after = []; highs_after = []
    for j in range(k + 2, len(c)):
        tc = t[j] + E
        q = j - k
        if ph[q]: last_ph = (q, h[q])
        if pl[q]: last_pl = (q, l[q])
        while zi < len(obs) and obs[zi]['born'] <= t[j]:
            z = dict(obs[zi]); z['st'] = 'wait'; z['idm'] = False; z['bornj'] = j; act.append(z); zi += 1
        keep = []
        for z in act:
            s = z['side']
            if j - z['bornj'] > age_bars * (P // E): continue
            # inducement: an E swing formed after the zone, in front of it
            if pl[q] and s == 1 and t[q] >= z['born'] and l[q] > z['top']: z['idm'] = True
            if ph[q] and s == -1 and t[q] >= z['born'] and h[q] < z['bot']: z['idm'] = True
            if (s == 1 and c[j] < z['bot'] - 0.25 * z['A']) or (s == -1 and c[j] > z['top'] + 0.25 * z['A']):
                continue                                      # zone failed
            if z['st'] == 'wait':
                tap = (l[j] <= z['top']) if s == 1 else (h[j] >= z['bot'])
                if tap and (z['idm'] or not need_idm):
                    lvl = last_ph if s == 1 else last_pl
                    if lvl is None: continue
                    z['st'] = 'tap'; z['ext'] = l[j] if s == 1 else h[j]; z['mss'] = lvl[1]; z['tj'] = j
                keep.append(z); continue
            if z['st'] == 'tap':
                z['ext'] = min(z['ext'], l[j]) if s == 1 else max(z['ext'], h[j])
                if j - z['tj'] > wait_bars: continue
                if (s == 1 and c[j] > z['mss']) or (s == -1 and c[j] < z['mss']):
                    kb = int(np.searchsorted(tb, tc, side='right') - 1)
                    bb = bias[kb] if kb >= 0 else 0
                    k5 = int(np.searchsorted(t5, tc))
                    if k5 < len(t5) and t5[k5] == tc and (not use_bias or bb == s):
                        # next opposing P swing that has not been taken out
                        kp = int(np.searchsorted(tP + P, tc, side='right') - 1)
                        tgt = None
                        lo = max(0, kp - 150)
                        if s == 1:
                            cand = [hP[x] for x in range(lo, kp - k) if phP[x] and hP[x] > c[j] and hP[x] >= hP[x + 1:kp + 1].max()]
                            tgt = min(cand) if cand else None
                        else:
                            cand = [lP[x] for x in range(lo, kp - k) if plP[x] and lP[x] < c[j] and lP[x] <= lP[x + 1:kp + 1].min()]
                            tgt = max(cand) if cand else None
                        sig.append(dict(t=int(tc), k5=k5, s=s, e=float(c[j]), stop=float(z['ext'] - s * 0.1 * AE[j]), A=float(AE[j]), tgt=tgt, bias=int(bb), hr=int((tc // 3600) % 24)))
                    continue
                keep.append(z)
        act = keep
    return sig

EXITS = {'S1 next opposing level (min 2R)': 'lvl', 'S2 fixed 2R': 2.0, 'S3 fixed 3R': 3.0,
         'S4 50% at 1R then BE, 50% to level': 'split', 'S5 fixed 3R, BE at +1R': 'f3be'}

def trades(fr, sig, cost, ex, slmax_atr=4.0, daystop=2, hold=2016):
    arr = (fr[300].o.values, fr[300].h.values, fr[300].l.values, fr[300].c.values, fr[300].t.values)
    out = []; busy = -1; dl = {}
    for e in sorted(sig, key=lambda x: x['t']):
        if e['k5'] <= busy: continue
        day = e['t'] // 86400
        if dl.get(day, 0) >= daystop: continue
        s, en, stop = e['s'], e['e'], e['stop']
        r = s * (en - stop)
        if r <= 0 or r > slmax_atr * e['A']: continue
        rr = r + cost / 2
        be = None
        if ex in ('lvl', 'split'):
            if e['tgt'] is None: continue
            Rz = s * (e['tgt'] - en) / rr
            if Rz < (2.0 if ex == 'lvl' else 1.5): continue
            tz = en + s * min(Rz, 15) * rr
            legs = [(1.0, tz)] if ex == 'lvl' else [(0.5, en + s * rr), (0.5, tz)]
            be = 'first' if ex == 'split' else None
        elif ex == 'f3be':
            legs = [(1.0, en + s * 3 * rr)]; be = 1.0
        else:
            legs = [(1.0, en + s * ex * rr)]
        res = sim_path(arr, e['k5'], en, s, stop, legs, cost, be_at=be, hold=hold)
        if res is None: continue
        R, how, xi = res
        out.append(dict(t=e['t'], R=R, how=how, s=s, hr=e['hr'], x=int(arr[4][xi]) + 300))
        busy = xi
        if R < 0: dl[day] = dl.get(day, 0) + 1
    return out
