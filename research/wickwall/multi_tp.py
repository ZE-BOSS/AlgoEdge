"""Run from the WICKWALL research folder (engine.py, sim2.py, v2.py and the Deriv event files); results: multi_tp.csv.
Results (Deriv year): see backend/wickwall/strategy.py TP_PLANS.
"""
"""How many take-profits, where, and how to split the lots: WICKWALL v2 trades on the Deriv year, same entries,
stops, costs and filters as the report; only the exits change. Conservative: stop and target in the same 5m bar = stop."""
import pickle, numpy as np, pandas as pd
from engine import load
from sim2 import entry_point, stats
from v2 import CFG, ld, SPLIT

def sim_multi(ev, arr, cost, legs, p1, trail=False, minz=1.5, maxz=10.0, buf=0.1, slmin=0.25, slmax=2.0, hold=576):
    """legs: [(weight, target)], target = R number, 'p1', 'zone', or ('mid',) halfway p1->zone. Weights sum to 1.
    After the first target fills, the rest go to breakeven (+cost). trail: after the 2nd fills, the rest go to TP1."""
    o, h, l, c, t = arr
    ep = entry_point(ev, o, h, l, c, 'e0')
    if ep is None: return None
    k0, e = ep; s, A, ext = ev['s'], ev['A'], ev['ext']
    stop = ext - s*buf*A; r = s*(e-stop)
    if r < slmin*A: stop = e - s*slmin*A; r = slmin*A
    if r > slmax*A: return None
    r += cost/2
    nz = ev['nz']
    if nz is None or (isinstance(nz, float) and np.isnan(nz)): return None
    Rz = s*(nz-e)/r
    if Rz < minz: return None
    Rz = min(Rz, maxz)
    def lvl(x):
        if x == 'zone': return Rz
        if x == 'p1': return p1
        if x == 'mid': return (p1 + Rz)/2
        return min(float(x), Rz)
    L = sorted([(lvl(x), w) for w, x in legs])
    tg = [e + s*x*r for x, _ in L]
    open_w = [w for _, w in L]; got = 0.0; cur_stop = stop; filled = 0
    st = k0+1; en = min(len(c), st+hold)
    if st >= en: return None
    for i in range(st, en):
        hi, lo = h[i], l[i]
        hit_stop = (lo <= cur_stop) if s == 1 else (hi >= cur_stop)
        if hit_stop:
            rest = sum(open_w); got += rest*(s*(cur_stop-e)-cost)/r
            how = 'L' if filled == 0 else ('B' if filled == 1 and abs(cur_stop - (e + s*cost)) < 1e-9 else 'W')
            return got, how, int(t[i])+300, k0, filled
        for j in range(len(tg)):
            if open_w[j] > 0 and ((hi >= tg[j]) if s == 1 else (lo <= tg[j])):
                got += open_w[j]*(s*(tg[j]-e)-cost)/r; open_w[j] = 0; filled += 1
                if filled == 1: cur_stop = e + s*cost
                if filled == 2 and trail: cur_stop = tg[0]
        if sum(open_w) <= 1e-12:
            return got, 'W', int(t[i])+300, k0, filled
    got += sum(open_w)*(s*(c[en-1]-e)-cost)/r
    return got, ('W' if got > 0 else 'T'), int(t[en-1])+300, k0, filled

def portfolio(events, arr, cost, select, daystop=2, **kw):
    out = []; busy = 0; dayloss = {}
    for ev in sorted(events, key=lambda e: e['t']):
        if ev['t'] < busy or not select(ev): continue
        day = ev['t']//86400
        if daystop and dayloss.get(day, 0) >= daystop: continue
        res = sim_multi(ev, arr, cost, **kw)
        if res is None: continue
        R, how, xt, k0, filled = res
        out.append(dict(t=int(arr[4][k0])+300, R=R, how=how, x=xt, filled=filled))
        busy = xt
        if R < 0: dayloss[day] = dayloss.get(day, 0) + 1
    return out

SCHEMES = {
  '1 TP: next zone':                         [(1, 'zone')],
  '1 TP: 1R':                                [(1, 1.0)],
  '1 TP: 1.5R':                              [(1, 1.5)],
  '1 TP: 2R':                                [(1, 2.0)],
  '2 TP: 50% TP1, 50% zone (v2 today)':      [(.5, 'p1'), (.5, 'zone')],
  '2 TP: 50% 1R, 50% zone':                  [(.5, 1.0), (.5, 'zone')],
  '2 TP: 70% TP1, 30% zone':                 [(.7, 'p1'), (.3, 'zone')],
  '2 TP: 30% TP1, 70% zone':                 [(.3, 'p1'), (.7, 'zone')],
  '3 TP: 1/3 TP1, 1/3 1R, 1/3 zone':         [(1/3, 'p1'), (1/3, 1.0), (1/3, 'zone')],
  '3 TP: 1/3 TP1, 1/3 1.5R, 1/3 zone':       [(1/3, 'p1'), (1/3, 1.5), (1/3, 'zone')],
  '3 TP: 1/3 TP1, 1/3 2R, 1/3 zone':         [(1/3, 'p1'), (1/3, 2.0), (1/3, 'zone')],
  '3 TP: 1/3 TP1, 1/3 halfway, 1/3 zone':    [(1/3, 'p1'), (1/3, 'mid'), (1/3, 'zone')],
  '3 TP: 50% TP1, 25% 1.5R, 25% zone':       [(.5, 'p1'), (.25, 1.5), (.25, 'zone')],
  '3 TP: 50% TP1, 30% 1R, 20% zone':         [(.5, 'p1'), (.3, 1.0), (.2, 'zone')],
  '3 TP: 40% TP1, 40% 1.5R, 20% zone':       [(.4, 'p1'), (.4, 1.5), (.2, 'zone')],
  '3 TP: 50% TP1, 25% 1.5R, 25% zone, trail':[(.5, 'p1'), (.25, 1.5), (.25, 'zone'), 'trail'],
  '3 TP: 1/3 TP1, 1/3 1.5R, 1/3 zone, trail':[(1/3, 'p1'), (1/3, 1.5), (1/3, 'zone'), 'trail'],
}
rows = []
for name in ['Gold', 'US Tech 100']:
    c = CFG[name]; m5 = load(c['sym'], 300); ev = ld(c['sym'], c['sets'])
    arr = (m5.o.values, m5.h.values, m5.l.values, m5.c.values, m5.t.values)
    for sc, legs in SCHEMES.items():
        trail = 'trail' in legs; legs = [x for x in legs if x != 'trail']
        T = portfolio(ev, arr, c['cost'], c['sel'], legs=legs, p1=c['p1'], trail=trail)
        st = stats(T, SPLIT)
        rows.append(dict(market=name, scheme=sc, n=st['n'], win=st['win'], avg=st['avg'], tot=st['tot'], pf=st['pf'], dd=st['dd'],
                         streak=st['streak'], pos_wk=st['pos_wk'], te=st['te'], ret1=st['ret1']))
D = pd.DataFrame(rows); D.to_csv('multi_tp.csv', index=False)
pd.set_option('display.width', 250); pd.set_option('display.max_rows', 100)
print(D.to_string(index=False))
