import sys, os, pickle, time, numpy as np, pandas as pd
from common import frames, cost_for, stats
from ww4h import zones_for, events_htf, run_trades, EXITS
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'out'); os.makedirs(OUT, exist_ok=True)
ZSETS = {'Z1 day/week + 4H multi-touch': ('pdw', 'clu4'), 'Z2 4H + daily first reaction': ('piv4', 'pivD'),
         'Z3 all HTF zones': ('pdw', 'clu4', 'piv4', 'pivD')}

def split_ts(sym):
    return pd.Timestamp('2026-06-01').timestamp() if ('Index' in sym or 'Boom' in sym or 'Crash' in sym) else pd.Timestamp('2024-07-01').timestamp()

def run(sym, g=14400):
    t0 = time.time()
    fr, df, pt = frames(sym)
    cost = cost_for(sym, df, pt); sp = split_ts(sym)
    rows = []; trades = {}
    for zn, zm in ZSETS.items():
        ev = events_htf(fr, zones_for(fr, zm), g)
        for tr_f in (False, True):
            for xn, ex in EXITS.items():
                tr = run_trades(fr, ev, cost, ex, trend=tr_f)
                R = np.array([x['R'] for x in tr]); T = np.array([x['t'] for x in tr])
                a = stats(R[T < sp]); b = stats(R[T >= sp])
                rows.append(dict(sym=sym, tf=g, zones=zn, trend=tr_f, exit=xn, cost=cost, **{'is_' + k: v for k, v in a.items()}, **{'oos_' + k: v for k, v in b.items()}))
                trades[(zn, tr_f, xn)] = tr
    pickle.dump(trades, open(os.path.join(OUT, f'ww4h_{g}_{sym}.pkl'), 'wb'))
    print(sym, g, round(time.time() - t0), 's', flush=True)
    return rows

if __name__ == '__main__':
    g = int(sys.argv[1]); syms = sys.argv[2:]
    rows = []
    for s in syms:
        rows += run(s, g)
        pd.DataFrame(rows).to_csv(os.path.join(OUT, f'ww4h_{g}_{syms[0]}_{len(syms)}.csv'), index=False)
