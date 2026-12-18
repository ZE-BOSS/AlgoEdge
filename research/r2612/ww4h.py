"""WICKWALL-4H: the zone wick-rejection idea with the rejection read on the 4H candle (Chris: '4H zones are the
strong reversals; on V90 (1s) the rejection shows on 4H, not 15m/5m').
Zones: previous day/week high-low (pdw), 4H multi-touch (clu4), 4H first reaction (piv4), daily first reaction (pivD).
Event: a 4H (or 1H) candle touches the zone from the correct side, closes back inside it with a reversal candle
(wick / pin / engulfing / star / tweezer / inside-bar break) or a sweep-and-reclaim. Entry at that close, stop beyond
the rejection extreme + 0.1 ATR."""
import numpy as np, pandas as pd
from common import C, frames, cost_for, stats, sim_path
from backend.wickwall import strategy as S

PAT = {'wick', 'pin', 'engulf', 'star', 'tweezer', 'ibreak'}

def zones_for(fr, methods):
    zs = []
    for m in methods:
        if m == 'pivD':
            z = C.piv_zones(fr[86400], 86400, 'pivD', 2, 2, 2.0, 10, 120 * 86400)
        else:
            z = S.zone_set(fr, m)
        for q in z: q.m = m
        zs += z
    return sorted(zs, key=lambda z: z.born)

def events_htf(fr, zs, g=14400, maxt=3):
    df = fr[g]; o, h, l, c, t = df.o.values, df.h.values, df.l.values, df.c.values, df.t.values
    A = C.atr(df); n = len(df)
    d1 = fr[86400]; de = d1.c.ewm(span=20).mean().values; dt_ = d1.t.values + 86400
    t5 = fr[300].t.values + 300
    active = []; zi = 0; out = []
    import copy
    zs = [copy.copy(z) for z in zs]
    for z in zs: z.touches = 0
    for j in range(5, n):
        tc = t[j] + g
        while zi < len(zs) and zs[zi].born <= t[j]:
            active.append(zs[zi]); zi += 1
        keep = []; hits = []
        for z in active:
            if tc - z.born > getattr(z, 'age', 30 * 86400) or z.touches >= min(maxt, getattr(z, 'maxt', 99)): continue
            s = -1 if z.side == 'S' else 1
            broke = (s == -1 and c[j] > z.top + 0.5 * A[j]) or (s == 1 and c[j] < z.bot - 0.5 * A[j])
            if broke:
                if getattr(z, 'flip', False):
                    nz = C.Zone('D' if s == -1 else 'S', z.top, z.bot, tc, z.tf + 'F', z.origin, z.strength)
                    nz.age = getattr(z, 'age', 30 * 86400); nz.flip = False; nz.maxt = getattr(z, 'maxt', 99); nz.m = z.m; nz.touches = 0
                    keep.append(nz)
                continue
            keep.append(z)
            touched = (h[j] >= z.bot) if s == -1 else (l[j] <= z.top)
            inside = (c[j] <= z.top) if s == -1 else (c[j] >= z.bot)
            appr = (c[j - 3] < z.bot) if s == -1 else (c[j - 3] > z.top)
            if not (touched and inside and appr): continue
            pats = C.candle_patterns(o, h, l, c, j, s, A[j]) & PAT
            if (s == -1 and h[j] > z.top and c[j] < z.top) or (s == 1 and l[j] < z.bot and c[j] > z.bot): pats = pats | {'sweep'}
            if pats: hits.append((z, s, pats))
        active = keep
        if not hits: continue
        k = int(np.searchsorted(dt_, tc, side='right') - 1); trd = int(np.sign(d1.c.values[k] - de[k])) if k >= 0 else 0
        k5 = int(np.searchsorted(t5, tc)); 
        if k5 >= len(t5) or t5[k5] != tc: continue
        done = set()
        for z, s, pats in hits:
            if s in done: continue
            done.add(s); z.touches += 1
            ext = max(h[j], h[j - 1]) if s == -1 and h[j - 1] >= z.bot else (h[j] if s == -1 else (min(l[j], l[j - 1]) if l[j - 1] <= z.top else l[j]))
            nz = None
            for z2 in active:
                if s == 1 and z2.side == 'S' and z2.bot > c[j]: nz = z2.bot if nz is None else min(nz, z2.bot)
                if s == -1 and z2.side == 'D' and z2.top < c[j]: nz = z2.top if nz is None else max(nz, z2.top)
            out.append(dict(t=int(tc), k5=k5, s=s, e=float(c[j]), ext=float(ext), A=float(A[j]), nz=nz, trd=trd, m=z.m,
                            pats='|'.join(sorted(pats)), hr=int((tc // 3600) % 24), ztop=float(z.top), zbot=float(z.bot)))
    return out

EXITS = {
    'E1 one TP at next zone': dict(kind='zone'),
    'E2 one TP at zone, BE at +1R': dict(kind='zone', be=1.0),
    'E3 one TP at zone, BE +1R, close on opposite 4H rejection': dict(kind='zone', be=1.0, opp=True),
    'E4 50% at 1R then BE, 50% to zone': dict(kind='split'),
    'E5 50% at 1R then BE, 50% to zone, close rest on opposite rejection': dict(kind='split', opp=True),
    'E6 fixed 2R': dict(kind='fixed', R=2.0),
    'E7 fixed 3R, BE at +1.5R': dict(kind='fixed', R=3.0, be=1.5),
}

def run_trades(fr, ev, cost, ex, trend=False, minz=1.5, slmin=0.3, slmax=2.5, daystop=2, hold=4320):
    arr = (fr[300].o.values, fr[300].h.values, fr[300].l.values, fr[300].c.values, fr[300].t.values)
    opp = {1: np.array(sorted({e['k5'] for e in ev if e['s'] == -1}), int), -1: np.array(sorted({e['k5'] for e in ev if e['s'] == 1}), int)}
    out = []; busy = -1; dl = {}
    for e in sorted(ev, key=lambda x: x['t']):
        if e['k5'] <= busy: continue
        if trend and e['trd'] != e['s']: continue
        day = e['t'] // 86400
        if daystop and dl.get(day, 0) >= daystop: continue
        s, en, A = e['s'], e['e'], e['A']
        stop = e['ext'] - s * 0.1 * A; r = s * (en - stop)
        if r < slmin * A: stop = en - s * slmin * A; r = slmin * A
        if r > slmax * A: continue
        rr = r + cost / 2
        k = ex['kind']
        if k in ('zone', 'split'):
            if e['nz'] is None: continue
            Rz = s * (e['nz'] - en) / rr
            if Rz < minz: continue
            tz = en + s * min(Rz, 10) * rr
            legs = [(1.0, tz)] if k == 'zone' else [(0.5, en + s * rr), (0.5, tz)]
        else:
            legs = [(1.0, en + s * ex['R'] * rr)]
        be = ex.get('be', 'first' if k == 'split' else None)
        res = sim_path(arr, e['k5'], en, s, stop, legs, cost, be_at=be, exit_idx=(opp[s] if ex.get('opp') else None), hold=hold)
        if res is None: continue
        R, how, xi = res
        out.append(dict(t=e['t'], R=R, how=how, s=s, m=e['m'], hr=e['hr'], x=int(arr[4][xi]) + 300, pats=e['pats']))
        busy = xi
        if R < 0: dl[day] = dl.get(day, 0) + 1
    return out
