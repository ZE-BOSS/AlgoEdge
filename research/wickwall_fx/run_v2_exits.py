"""WICKWALL v2 exactly as shipped (strategy.PROFILES: zones, hour rules, trend filter, TP1) on gold and US Tech 100,
over the longer cached history (gold 2021-10..2026-09, US Tech 2024-01..2026-09), with Chris's exit ideas.
Split: in-sample before 2025-01-01, out-of-sample after (the shipped v2 rules were fitted on the Deriv 2026 year,
so 2021-2024 gold is a genuine before-the-fact test)."""
import sys, os, pickle
sys.path.insert(0, '.'); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np, pandas as pd
from data import frames
from backend.wickwall import strategy as S, core as C
from run_fx import events_cached, rej15_index, portfolio, stats, OUT

COST = {'XAUUSD': 0.30, 'US_Tech_100': 1.5}
PROF = {'XAUUSD': S.PROFILES['XAUUSD'], 'US_Tech_100': S.PROFILES['US Tech 100']}
SPLIT = pd.Timestamp('2025-01-01').timestamp()

def exits(p1):
    return {
        'X0 shipped: 50% at TP1, BE, 50% to zone': dict(legs=[(.5, 'p1'), (.5, 'zone')], p1=p1),
        'X1 page default: 30% at TP1, BE, 70% to zone': dict(legs=[(.3, 'p1'), (.7, 'zone')], p1=p1),
        'X2 one TP at next zone': dict(legs=[(1, 'zone')], p1=p1, be_at=None),
        'X3 one TP at zone, BE at +1R': dict(legs=[(1, 'zone')], p1=p1, be_at=1.0),
        'X4 one TP at zone, BE +1R, close on opposite zone rejection': dict(legs=[(1, 'zone')], p1=p1, be_at=1.0, opp='zone'),
        'X5 one TP at zone, BE +1R, close on any opposite 15m reversal once +1R': dict(legs=[(1, 'zone')], p1=p1, be_at=1.0, opp='c15', opp_min_R=1.0),
        'X6 50% at 1R, BE, rest to zone, close rest on opposite zone rejection': dict(legs=[(.5, 1.0), (.5, 'zone')], p1=1.0, opp='zone'),
        'X8 30% at TP1, BE, 70% to zone, close rest on opposite zone rejection': dict(legs=[(.3, 'p1'), (.7, 'zone')], p1=p1, opp='zone'),
        'X9 one TP at zone, close on opposite zone rejection (no BE)': dict(legs=[(1, 'zone')], p1=p1, be_at=None, opp='zone'),
    }

rows = []
for sym in ('XAUUSD', 'US_Tech_100'):
    fr, df, pt = frames(sym)
    prof = PROF[sym]; cost = COST[sym]
    arr = (fr[300].o.values, fr[300].h.values, fr[300].l.values, fr[300].c.values, fr[300].t.values)
    evs = {m: events_cached(sym, fr, m) for m in ('pdw', 'clu4', 'piv1', 'piv4')}
    ev = [e for m in prof['zones'] for e in evs[m]]
    allev = [e for m in prof['zones'] for e in evs[m] if e['pats'] & S.P15]
    oppz = {s: np.unique(np.array([e['i5'] for e in allev if e['s'] == -s], int)) for s in (1, -1)}
    oppc = {s: rej15_index(fr, -s) for s in (1, -1)}
    sel = lambda e, prof=prof: S.selected(prof, e)
    tr_all = {}
    for xn, xr in exits(prof['p1']).items():
        kw = dict(xr); o = kw.pop('opp', None)
        oppf = (lambda s: oppz[s]) if o == 'zone' else ((lambda s: oppc[s]) if o == 'c15' else None)
        tr = portfolio(ev, arr, cost, sel, oppf=oppf, **kw)
        ins = [x for x in tr if x['t'] < SPLIT]; oos = [x for x in tr if x['t'] >= SPLIT]
        y26 = [x for x in tr if x['t'] >= pd.Timestamp('2026-01-01').timestamp()]
        rows.append(dict(sym=sym, exit=xn, **{f'is_{k}': v for k, v in stats(ins).items()}, **{f'oos_{k}': v for k, v in stats(oos).items()},
                         **{f'y26_{k}': v for k, v in stats(y26).items()}))
        tr_all[xn] = tr
        print(sym, xn[:3], stats(ins).get('tot'), stats(oos).get('tot'), flush=True)
    pickle.dump(tr_all, open(os.path.join(OUT, f'v2exits_{sym}.pkl'), 'wb'))
pd.DataFrame(rows).to_csv(os.path.join(OUT, 'v2_exits_gold_nas.csv'), index=False)
