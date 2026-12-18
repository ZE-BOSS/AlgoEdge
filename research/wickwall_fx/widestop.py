"""FX: does a wider minimum stop (so the spread is a smaller share of the risk) rescue the gross edge?"""
import sys, os, json
sys.path.insert(0, '../..'); sys.path.insert(0, '.')
import numpy as np, pandas as pd
from data import frames
from backend.wickwall import strategy as S
from run_fx import events_cached, portfolio, stats, PROFILES, EXITS, COST, SPLIT
rows = []
for sym in ('GBPJPY', 'EURUSD', 'GBPUSD', 'AUDUSD'):
    fr, df, pt = frames(sym)
    arr = (fr[300].o.values, fr[300].h.values, fr[300].l.values, fr[300].c.values, fr[300].t.values)
    evs = {m: events_cached(sym, fr, m) for m in ('pdw', 'clu4', 'piv1', 'piv4')}
    for pn in list(PROFILES)[:3]:
        pr = PROFILES[pn]; ev = [e for m in pr['zones'] for e in evs[m]]
        sel = lambda e, pr=pr: bool(e['pats'] & S.P15) and (not pr['trend'] or e['withD'] or e['both'])
        for slmin in (0.25, 0.75, 1.0, 1.5):
            for xn in ('X2 one TP at next zone, no BE', 'X3 one TP at zone, BE once +1R'):
                key = [k for k in EXITS if k.startswith(xn[:2])][0]
                kw = dict(EXITS[key]); kw.pop('opp', None)
                tr = portfolio(ev, arr, COST[sym], sel, slmin=slmin, slmax=max(2.0, slmin + 0.5), **kw)
                a = stats([x for x in tr if x['t'] < SPLIT]); b = stats([x for x in tr if x['t'] >= SPLIT])
                rows.append(dict(sym=sym, prof=pn[:2], slmin=slmin, exit=xn[:2], is_n=a.get('n'), is_avg=a.get('avg'), is_tot=a.get('tot'),
                                 oos_n=b.get('n'), oos_avg=b.get('avg'), oos_tot=b.get('tot'), oos_dd=b.get('dd')))
        print(sym, pn[:2], flush=True)
d = pd.DataFrame(rows); d.to_csv('out/fx_widestop.csv', index=False)
pd.set_option('display.width', 200)
print(d.pivot_table(index=['prof', 'exit', 'slmin'], columns='sym', values=['is_tot', 'oos_tot']).round(0).to_string())
