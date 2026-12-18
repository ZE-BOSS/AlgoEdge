import sys, os, pickle, time, numpy as np, pandas as pd
from common import frames, cost_for, stats
from slp import signals, trades, EXITS
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'out')
SCALES = {'swing D>4H>1H': (86400, 14400, 3600), 'intraday 4H>1H>15m': (14400, 3600, 900), 'scalp 1H>15m>5m': (3600, 900, 300)}
def split_ts(sym): return pd.Timestamp('2026-06-01').timestamp() if 'Index' in sym else pd.Timestamp('2024-07-01').timestamp()
def run(sym):
    t0 = time.time(); fr, df, pt = frames(sym); cost = cost_for(sym, df, pt); sp = split_ts(sym)
    rows = []; allt = {}
    for sn, (B, P, E) in SCALES.items():
        for idm in (True, False):
            sig = signals(fr, B, P, E, need_idm=idm)
            for xn, ex in EXITS.items():
                tr = trades(fr, sig, cost, ex)
                R = np.array([x['R'] for x in tr]); T = np.array([x['t'] for x in tr])
                a = stats(R[T < sp]); b = stats(R[T >= sp])
                rows.append(dict(sym=sym, scale=sn, inducement=idm, exit=xn, nsig=len(sig), **{'is_' + k: v for k, v in a.items()}, **{'oos_' + k: v for k, v in b.items()}))
                allt[(sn, idm, xn)] = tr
    pickle.dump(allt, open(os.path.join(OUT, f'slp_{sym}.pkl'), 'wb'))
    print(sym, round(time.time() - t0), 's', flush=True)
    return rows
if __name__ == '__main__':
    syms = sys.argv[1:]; rows = []
    for s in syms:
        rows += run(s); pd.DataFrame(rows).to_csv(os.path.join(OUT, f'slp_{syms[0]}_{len(syms)}.csv'), index=False)
