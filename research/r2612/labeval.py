"""Evaluate every combination of components (entry TF x zone x confirmation x trend filter x exit) per asset from the
candidate tables lab.py built. One position at a time. Writes out/lab/grid_<sym>.csv."""
import os, sys, pickle, itertools, numpy as np, pandas as pd
from lab import OUT, ZB, TB
from syn_strats import lots_for

TRIG = {'touch': TB['touch'], 'wick': TB['wick'], 'pin': TB['pin'], 'engulf': TB['engulf'], 'star': TB['star'], 'dbl': TB['dbl'],
        'rej': TB['wick'] | TB['pin'] | TB['engulf'] | TB['star'], 'ql': TB['ql'], 'mss': TB['mss']}
ZONE = {'sw4': ZB['sw4'], 'pdw': ZB['pdw'], 'obf': ZB['obf'], 'dbos': ZB['dbos'], 'any': 15}
FILT = ['none', 'd_ema', 'd_ms', 'h4_ms', 'h4_e', 'td', 'td2']

def fmask(df, f):
    s = df.s.values
    if f == 'none': return np.ones(len(df), bool)
    if f in ('d_ema', 'd_ms', 'h4_ms', 'h4_e'): return df[f].values == s
    if f == 'td': return (df.d_ms.values == s) & (df.h4_ms.values == s)
    if f == 'td2': return (df.d_ema.values == s) & (df.h4_ms.values == s)

def run(sym):
    d = pickle.load(open(os.path.join(OUT, f'cand_{sym}.pkl'), 'rb')); m = d['meta']; c = d['cand'].sort_values('t').reset_index(drop=True)
    split = pd.Timestamp('2026-06-01').timestamp() if m['syn'] else pd.Timestamp('2024-07-01').timestamp()
    weeks = (m['t1'] - m['t0']) / 604800
    ex_keys = [k[2:] for k in c.columns if k.startswith('R_')]
    lots = lots_for(c.rr.values, 20.0, m['vmin'], m['step']) if m['syn'] else 20.0 / c.rr.values
    usd_per_R = c.rr.values * lots
    yr = pd.to_datetime(c.t.values, unit='s').year.values
    rows = []
    T = c.t.values; K5 = c.k5.values
    FM = {f: fmask(c, f) for f in FILT}
    for E in (14400, 3600, 900, 300):
        mE = c.E.values == E
        for tn, tbits in TRIG.items():
            if E == 300 and tn != 'mss': continue
            mT = mE & ((c.tb.values & tbits) != 0)
            if tn not in ('ql', 'mss'): mT &= (c.tb.values & (TB['ql'] | TB['mss'])) == 0
            for zn, zbits in ZONE.items():
                mZ = mT & ((c.zb.values & zbits) != 0)
                for f in FILT:
                    idx = np.where(mZ & FM[f])[0]
                    if len(idx) < 10: continue
                    for ek in ex_keys:
                        Rcol = c['R_' + ek].values; Xcol = c['X_' + ek].values
                        busy = -1; sel = []
                        for i in idx:
                            if K5[i] <= busy or np.isnan(Rcol[i]): continue
                            sel.append(i); busy = Xcol[i]
                        if len(sel) < 10: continue
                        sel = np.array(sel); R = Rcol[sel]; usd = R * usd_per_R[sel]
                        eq = np.cumsum(usd); dd = float((np.maximum.accumulate(np.r_[0, eq])[1:] - eq).max())
                        eqR = np.cumsum(R); ddR = float((np.maximum.accumulate(np.r_[0, eqR])[1:] - eqR).max())
                        a = T[sel] < split
                        st = mx = 0
                        for x in R:
                            st = st + 1 if x < -1e-6 else 0; mx = max(mx, st)
                        row = dict(sym=sym, E=E, trig=tn, zone=zn, filt=f, exit=ek, n=len(sel), per_wk=round(len(sel) / weeks, 2),
                                   win=round(float((R > 1e-6).mean()), 3), avgR=round(float(R.mean()), 3), totR=round(float(R.sum()), 1),
                                   ddR=round(ddR, 1), isR=round(float(R[a].sum()), 1), oosR=round(float(R[~a].sum()), 1),
                                   n_is=int(a.sum()), usd=round(float(usd.sum()), 0), dd_usd=round(dd, 0), risk_usd=round(float(usd_per_R[sel].mean()), 1),
                                   streak=mx, r26=round(float(R[yr[sel] == 2026].sum()), 1))
                        if not m['syn']:
                            for y in range(2022, 2027): row[f'y{y}'] = round(float(R[yr[sel] == y].sum()), 1)
                        rows.append(row)
    g = pd.DataFrame(rows); g.to_csv(os.path.join(OUT, f'grid_{sym}.csv'), index=False)
    print(sym, len(g), flush=True)

if __name__ == '__main__':
    for s in sys.argv[1:]:
        run(s)
