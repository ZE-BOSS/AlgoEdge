import sys, os, json
sys.path.insert(0, '../..'); sys.path.insert(0, '.')
import numpy as np
from data import frames
from backend.wickwall import strategy as S
from run_fx import events_cached, portfolio, stats, PROFILES, EXITS
out = {}
for sym in ('GBPJPY', 'EURUSD', 'GBPUSD', 'AUDUSD'):
    fr, df, pt = frames(sym)
    arr = (fr[300].o.values, fr[300].h.values, fr[300].l.values, fr[300].c.values, fr[300].t.values)
    evs = {m: events_cached(sym, fr, m) for m in ('pdw', 'clu4', 'piv1', 'piv4', 'piv4s')}
    for pn in list(PROFILES)[:4]:
        pr = PROFILES[pn]; ev = [e for m in pr['zones'] for e in evs[m]]
        sel = lambda e, pr=pr: bool(e['pats'] & S.P15) and (not pr['trend'] or e['withD'] or e['both'])
        for xn in list(EXITS)[:3]:
            kw = dict(EXITS[xn]); kw.pop('opp', None)
            tr = portfolio(ev, arr, 0.0, sel, **kw)
            out[f'{sym}|{pn[:2]}|{xn[:2]}'] = stats(tr)
            print(sym, pn[:2], xn[:2], stats(tr)['n'], stats(tr)['avg'], stats(tr)['tot'], flush=True)
json.dump(out, open('out/fx_gross.json', 'w'), indent=1)
