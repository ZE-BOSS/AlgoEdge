"""Shared research pieces for the Dec 2026 strategy study (research/r2612).
Costs are round-trip in price. Same-bar stop and target = stop (conservative). No look-ahead: every zone is used only
after the bar that confirms it has closed."""
import os, sys, json, numpy as np, pandas as pd
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from backend.wickwall import core as C
from data import frames, m5 as load_m5

SPECS = json.load(open(os.path.join(ROOT, 'data/deriv_new/specs.json')))
FX_COST = {'EURUSD': 0.00010, 'GBPUSD': 0.00014, 'AUDUSD': 0.00013, 'GBPJPY': 0.022, 'USDJPY': 0.013, 'EURJPY': 0.018,
           'XAUUSD': 0.30, 'US_Tech_100': 1.5, 'US_SP_500': 0.6}

def cost_for(sym, df=None, pt=None):
    if sym in FX_COST: return FX_COST[sym]
    name = sym.replace('_', ' ')
    sp = SPECS.get(name, {})
    p = sp.get('point', pt or 0.001)
    med = float(np.median(df.sp.values)) if df is not None else sp.get('spread', 0)
    return 1.3 * med * p            # synthetic: median bar spread x 1.3 (the bar value is the bar's minimum)

def stats(R, t=None):
    R = np.asarray(R, float)
    if len(R) == 0: return dict(n=0, win=0, avg=0, tot=0, pf=0, dd=0, streak=0)
    eq = np.cumsum(R); dd = float((np.maximum.accumulate(np.r_[0, eq])[1:] - eq).max())
    st = mx = 0
    for x in R:
        st = st + 1 if x < -1e-6 else 0; mx = max(mx, st)
    pos, neg = R[R > 0].sum(), -R[R < 0].sum()
    return dict(n=int(len(R)), win=round(float((R > 1e-6).mean()), 3), avg=round(float(R.mean()), 3), tot=round(float(R.sum()), 1),
                pf=round(float(pos / neg), 2) if neg > 0 else 99.0, dd=round(dd, 1), streak=int(mx))

def sim_path(arr, k0, e, s, stop, legs, cost, be_at='first', exit_idx=None, hold=4320):
    """Generic exit engine on 5m bars from bar k0+1. legs: [(weight, target_price)]. exit_idx: sorted 5m indices
    where a close-now signal fires (close at that bar's close). Returns (R, how, exit_bar)."""
    o, h, l, c, t = arr
    r = s * (e - stop) + cost / 2
    if r <= 0: return None
    L = sorted(legs, key=lambda x: s * x[1]); tg = [p for _, p in L]; w = [x for x, _ in L]
    got = 0.0; cur = stop; filled = 0; best = 0.0
    st = k0 + 1; en = min(len(c), st + hold)
    if st >= en: return None
    ex = set()
    if exit_idx is not None and len(exit_idx):
        a = np.searchsorted(exit_idx, st); b = np.searchsorted(exit_idx, en); ex = set(exit_idx[a:b].tolist())
    for i in range(st, en):
        if (l[i] <= cur) if s == 1 else (h[i] >= cur):
            got += sum(w) * (s * (cur - e) - cost) / r
            return got, ('L' if filled == 0 and cur == stop else 'B'), i
        for j in range(len(tg)):
            if w[j] > 0 and ((h[i] >= tg[j]) if s == 1 else (l[i] <= tg[j])):
                got += w[j] * (s * (tg[j] - e) - cost) / r; w[j] = 0; filled += 1
                if be_at == 'first' and filled == 1: cur = e + s * cost
        if sum(w) <= 1e-12: return got, 'W', i
        best = max(best, s * ((h[i] if s == 1 else l[i]) - e) / r)
        if isinstance(be_at, (int, float)) and best >= be_at and s * (cur - e) < s * cost: cur = e + s * cost
        if i in ex:
            got += sum(w) * (s * (c[i] - e) - cost) / r
            return got, 'X', i
    got += sum(w) * (s * (c[en - 1] - e) - cost) / r
    return got, 'T', en - 1
