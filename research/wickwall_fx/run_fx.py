"""WICKWALL v2 on forex (GBPJPY, EURUSD, GBPUSD, AUDUSD) + exit variants. In-sample 2021-10..2024-06, OOS 2024-07..2026-09.
Costs: the pair's median spread + 0.2 pip slippage per round trip. Stop and target inside one 5m bar = stop (conservative)."""
import sys, os, pickle, json, time
sys.path.insert(0, '.'); sys.path.insert(0, os.path.dirname(__file__))
import numpy as np, pandas as pd
from data import frames
from backend.wickwall import strategy as S, core as C

OUT = os.path.join(os.path.dirname(__file__), 'out'); os.makedirs(OUT, exist_ok=True)
# Round-trip cost in price (spread + slippage). The cached M5 spreads are each bar's MINIMUM, so they are too low.
COST = {'EURUSD': 0.00010, 'GBPUSD': 0.00014, 'AUDUSD': 0.00013, 'GBPJPY': 0.022, 'USDJPY': 0.013, 'EURJPY': 0.018, 'XAUUSD': 0.30, 'US_Tech_100': 1.5}
SPLIT = pd.Timestamp('2024-07-01').timestamp()
STRONG = {'engulf', 'pin', 'star'}

def events_cached(sym, fr, method, tag=''):
    p = os.path.join(OUT, f'ev_{sym}_{method}{tag}.pkl')
    if os.path.exists(p): return pickle.load(open(p, 'rb'))
    if method == 'piv4s':
        zs = C.piv_zones(fr[14400], 14400, 'piv4s', 2, 2, 3.5, 12, 45*86400)
    else:
        zs = S.zone_set(fr, method)
    ev = C.gen_events(None, fr, [], extra=zs)
    for e in ev:
        pats = e['pats']
        e['both'] = any(p.endswith('15') for p in pats) and any(p[-1] == '5' and not p.endswith('15') for p in pats)
        e['withD'] = e['s'] == e['trd']; e['method'] = method
    pickle.dump(ev, open(p, 'wb'))
    return ev

def rej15_index(fr, side):
    """5m bar indices where a 15m candle closes with a strong reversal in direction `side` (+1 bullish, -1 bearish)."""
    m15, m5 = fr[900], fr[300]
    o, h, l, c, t = m15.o.values, m15.h.values, m15.l.values, m15.c.values, m15.t.values
    A = C.atr(m15)
    idx = []
    for j in range(3, len(c)):
        if C.candle_patterns(o, h, l, c, j, side, A[j]) & STRONG:
            idx.append(t[j] + 900)
    # map close time to the 5m bar whose close == that time
    t5 = m5.t.values + 300
    k = np.searchsorted(t5, np.array(idx))
    k = k[(k < len(t5))]
    return np.unique(k[t5[k] == np.array(idx)[:len(k)]]) if len(k) else np.array([], int)

def simx(ev, arr, cost, legs, p1, be_at='first', opp=None, opp_min_R=None, minz=1.5, maxz=10.0, buf=0.1, slmin=0.25, slmax=2.0, hold=576):
    o, h, l, c, t = arr
    ep = C.entry_point(ev, o, h, l, c, 'e0')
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
        return min(float(x), Rz)
    L = sorted([(lvl(x), w) for w, x in legs]); tg = [e + s*x*r for x, _ in L]; open_w = [w for _, w in L]
    got = 0.0; cur = stop; filled = 0; best = 0.0
    st = k0+1; en = min(len(c), st+hold)
    if st >= en: return None
    oppset = None
    if opp is not None:
        a = np.searchsorted(opp, st); b = np.searchsorted(opp, en)
        oppset = set(opp[a:b].tolist())
    for i in range(st, en):
        hi, lo = h[i], l[i]
        if (lo <= cur) if s == 1 else (hi >= cur):
            rest = sum(open_w); got += rest*(s*(cur-e)-cost)/r
            how = 'L' if (filled == 0 and cur == stop) else ('B' if abs(cur-(e+s*cost)) < 1e-12 and filled <= 1 else 'W')
            return got, how, int(t[i])+300, k0
        for j in range(len(tg)):
            if open_w[j] > 0 and ((hi >= tg[j]) if s == 1 else (lo <= tg[j])):
                got += open_w[j]*(s*(tg[j]-e)-cost)/r; open_w[j] = 0; filled += 1
                if be_at == 'first' and filled == 1: cur = e + s*cost
        if sum(open_w) <= 1e-12: return got, 'W', int(t[i])+300, k0
        best = max(best, s*((hi if s == 1 else lo)-e)/r)
        if isinstance(be_at, (int, float)) and best >= be_at and s*(cur-e) < s*cost: cur = e + s*cost
        if oppset and i in oppset and (opp_min_R is None or best >= opp_min_R):
            px = c[i]; got += sum(open_w)*(s*(px-e)-cost)/r
            return got, ('X' if got >= 0 else 'XL'), int(t[i])+300, k0
    got += sum(open_w)*(s*(c[en-1]-e)-cost)/r
    return got, 'T', int(t[en-1])+300, k0

def portfolio(events, arr, cost, select, oppf=None, daystop=2, **kw):
    out = []; busy = 0; dayloss = {}
    for ev in sorted(events, key=lambda e: e['t']):
        if ev['t'] < busy or not select(ev): continue
        day = ev['t']//86400
        if daystop and dayloss.get(day, 0) >= daystop: continue
        res = simx(ev, arr, cost, opp=(oppf(ev['s']) if oppf else None), **kw)
        if res is None: continue
        R, how, xt, k0 = res
        out.append(dict(t=int(arr[4][k0])+300, R=R, how=how, x=xt, s=ev['s'], m=ev['method'], hr=int(ev['hr']), pats='|'.join(sorted(ev['pats']))))
        busy = xt
        if R < 0: dayloss[day] = dayloss.get(day, 0) + 1
    return out

def stats(tr):
    if not tr: return dict(n=0)
    R = np.array([x['R'] for x in tr]); eq = np.cumsum(R); dd = float((np.maximum.accumulate(np.r_[0, eq])[1:] - eq).max())
    st = 0; mx = 0
    for x in R:
        st = st+1 if x < 0 else 0; mx = max(mx, st)
    yrs = (tr[-1]['t'] - tr[0]['t'])/86400/365.25 or 1
    return dict(n=len(R), win=round(float((R > 1e-6).mean()), 3), avg=round(float(R.mean()), 3), tot=round(float(R.sum()), 1),
                pf=round(float(R[R > 0].sum()/max(1e-9, -R[R < 0].sum())), 2), dd=round(dd, 1), streak=mx, per_yr=round(len(R)/yrs, 1))

PROFILES = {
    'P1 gold-style (day/week + 4H multi-touch)': dict(zones=('pdw', 'clu4'), trend=False),
    'P2 US-Tech-style (1H+4H first reaction, trend)': dict(zones=('piv1', 'piv4'), trend=True),
    'P3 4H only (4H multi-touch + 4H first reaction)': dict(zones=('clu4', 'piv4'), trend=False),
    'P4 4H strong reversal only (3.5 ATR)': dict(zones=('piv4s',), trend=False),
    'P5 4H only + daily trend': dict(zones=('clu4', 'piv4'), trend=True),
}
EXITS = {
    'X0 v2: 50% at TP1(0.5R), BE, rest to zone': dict(legs=[(.5, 'p1'), (.5, 'zone')], p1=0.5),
    'X1 30% at TP1(0.5R), BE, 70% to zone': dict(legs=[(.3, 'p1'), (.7, 'zone')], p1=0.5),
    'X2 one TP at next zone, no BE': dict(legs=[(1, 'zone')], p1=0.5, be_at=None),
    'X3 one TP at zone, BE once +1R': dict(legs=[(1, 'zone')], p1=0.5, be_at=1.0),
    'X4 one TP at zone, BE +1R, close on opposite zone rejection': dict(legs=[(1, 'zone')], p1=0.5, be_at=1.0, opp='zone'),
    'X5 one TP at zone, BE +1R, close on any opposite 15m reversal once +1R': dict(legs=[(1, 'zone')], p1=0.5, be_at=1.0, opp='c15', opp_min_R=1.0),
    'X6 50% at 1R, BE, rest to zone, close rest on opposite zone rejection': dict(legs=[(.5, 1.0), (.5, 'zone')], p1=1.0, opp='zone'),
    'X7 one TP at 2R, BE +1R': dict(legs=[(1, 2.0)], p1=0.5, be_at=1.0),
}

def run(sym):
    t0 = time.time()
    fr, df, pt = frames(sym)
    pip = pt*10
    cost = COST.get(sym, float(np.median(df.sp.values))*pt + 0.3*pip)
    arr = (fr[300].o.values, fr[300].h.values, fr[300].l.values, fr[300].c.values, fr[300].t.values)
    evs = {m: events_cached(sym, fr, m) for m in ('pdw', 'clu4', 'piv1', 'piv4', 'piv4s')}
    allev = [e for m in ('pdw', 'clu4', 'piv1', 'piv4') for e in evs[m] if e['pats'] & S.P15]
    oppz = {s: np.unique(np.array([e['i5'] for e in allev if e['s'] == -s], int)) for s in (1, -1)}
    oppc = {s: rej15_index(fr, -s) for s in (1, -1)}
    rows = []; trades = {}
    for pn, pr in PROFILES.items():
        ev = [e for m in pr['zones'] for e in evs[m]]
        sel = lambda e, pr=pr: bool(e['pats'] & S.P15) and (not pr['trend'] or e['withD'] or e['both'])
        for xn, xr in EXITS.items():
            kw = dict(xr); o = kw.pop('opp', None)
            oppf = (lambda s: oppz[s]) if o == 'zone' else ((lambda s: oppc[s]) if o == 'c15' else None)
            tr = portfolio(ev, arr, cost, sel, oppf=oppf, **kw)
            ins = [x for x in tr if x['t'] < SPLIT]; oos = [x for x in tr if x['t'] >= SPLIT]
            rows.append(dict(sym=sym, profile=pn, exit=xn, **{f'is_{k}': v for k, v in stats(ins).items()}, **{f'oos_{k}': v for k, v in stats(oos).items()}))
            trades[(pn, xn)] = tr
    pickle.dump(trades, open(os.path.join(OUT, f'trades_{sym}.pkl'), 'wb'))
    print(sym, 'cost', cost, 'done', round(time.time()-t0), 's', flush=True)
    return rows

if __name__ == '__main__':
    syms = sys.argv[1:] or ['GBPJPY', 'EURUSD', 'GBPUSD', 'AUDUSD']
    allrows = []
    for s in syms:
        allrows += run(s)
        pd.DataFrame(allrows).to_csv(os.path.join(OUT, 'fx_results_' + '_'.join(syms) + '.csv'), index=False)
