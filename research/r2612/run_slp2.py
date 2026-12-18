"""SLP rule check, pooled per market group: does the 'double break of structure' order block beat a single-break one?
does the inducement filter help? does the daily bias filter help? Trending vs ranging (20-day efficiency ratio)."""
import sys, os, pickle, numpy as np, pandas as pd
from common import frames, cost_for, stats
from slp import signals, trades
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'out')
GROUPS = {'FX': ['GBPJPY', 'EURUSD', 'GBPUSD', 'AUDUSD'], 'Gold': ['XAUUSD'], 'US Tech': ['US_Tech_100'],
          'Vol (1s)': ['Volatility_90_(1s)_Index', 'Volatility_75_(1s)_Index', 'Volatility_50_(1s)_Index', 'Volatility_25_(1s)_Index', 'Volatility_100_(1s)_Index']}
SCALES = {'scalp 1H>15m>5m': (3600, 900, 300), 'intraday 4H>1H>15m': (14400, 3600, 900), 'swing D>4H>1H': (86400, 14400, 3600)}
VARIANTS = {'A double BOS + inducement + bias': dict(minbreaks=2, need_idm=True, use_bias=True),
            'B single BOS + inducement + bias': dict(minbreaks=1, need_idm=True, use_bias=True),
            'C double BOS, no inducement, bias': dict(minbreaks=2, need_idm=False, use_bias=True),
            'D double BOS + inducement, no bias': dict(minbreaks=2, need_idm=True, use_bias=False),
            'E single BOS, nothing else': dict(minbreaks=1, need_idm=False, use_bias=False)}
EXITS = {'2R': 2.0, '3R': 3.0, 'level': 'lvl', '3R BE1R': 'f3be'}

def er(fr):
    d = fr[86400]; c = d.c.values; t = d.t.values + 86400
    e = np.full(len(c), np.nan)
    for i in range(20, len(c)):
        den = np.abs(np.diff(c[i - 20:i + 1])).sum(); e[i] = abs(c[i] - c[i - 20]) / den if den > 0 else 0
    return t, e

rows = []; keep = {}
for gname, syms in GROUPS.items():
    acc = {}
    for sym in syms:
        fr, df, pt = frames(sym); cost = cost_for(sym, df, pt); te, ev = er(fr)
        for sn, sc in SCALES.items():
            for vn, kw in VARIANTS.items():
                sig = signals(fr, *sc, **kw)
                for xn, ex in EXITS.items():
                    tr = trades(fr, sig, cost, ex)
                    for x in tr:
                        k = np.searchsorted(te, x['t'], side='right') - 1; x['er'] = float(ev[k]) if k >= 0 else np.nan; x['sym'] = sym
                    acc.setdefault((sn, vn, xn), []).extend(tr)
        print(gname, sym, flush=True)
    for (sn, vn, xn), tr in acc.items():
        tr.sort(key=lambda x: x['t']); R = np.array([x['R'] for x in tr]); E = np.array([x['er'] for x in tr])
        yrs = (tr[-1]['t'] - tr[0]['t']) / 86400 / 365.25 if len(tr) > 1 else 1
        rows.append(dict(group=gname, scale=sn, variant=vn, exit=xn, **stats(R), per_yr=round(len(R) / max(yrs, 0.1), 1),
                         trend_avg=round(float(R[E >= 0.3].mean()), 3) if (E >= 0.3).any() else np.nan, trend_n=int((E >= 0.3).sum()),
                         range_avg=round(float(R[E < 0.3].mean()), 3) if (E < 0.3).any() else np.nan, range_n=int((E < 0.3).sum()),
                         h1=stats(R[:len(R) // 2])['tot'], h2=stats(R[len(R) // 2:])['tot']))
    keep[gname] = acc
    pd.DataFrame(rows).to_csv(os.path.join(OUT, 'slp2.csv'), index=False)
pickle.dump(keep, open(os.path.join(OUT, 'slp2_trades.pkl'), 'wb'))
