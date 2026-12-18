"""Load cached M5 bars (data/edge_lab/bars, data/deriv_new) into the frames dict WICKWALL uses."""
import numpy as np, pandas as pd, os
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FX = os.path.join(ROOT, 'data/edge_lab/bars')
SYN = os.path.join(ROOT, 'data/deriv_new')

def m5(sym):
    p = os.path.join(FX, sym + '.npz')
    if not os.path.exists(p):
        p = os.path.join(SYN, sym.replace(' ', '_') + '_M5.npz')
    d = np.load(p)
    df = pd.DataFrame({'t': d['time'].astype(np.int64), 'o': d['open'], 'h': d['high'], 'l': d['low'], 'c': d['close']})
    sp = d['spread'] if 'spread' in d.files else d['spread_points']
    pt = float(d['point']) if 'point' in d.files else None
    df['sp'] = sp
    return df.drop_duplicates('t').sort_values('t').reset_index(drop=True), pt

def resample(df, g):
    k = (df.t // g) * g
    out = df.groupby(k).agg(o=('o', 'first'), h=('h', 'max'), l=('l', 'min'), c=('c', 'last'))
    out.index.name = 't'
    return out.reset_index()

def frames(sym, start=None, end=None):
    df, pt = m5(sym)
    if start: df = df[df.t >= pd.Timestamp(start).timestamp()]
    if end: df = df[df.t < pd.Timestamp(end).timestamp()]
    df = df.reset_index(drop=True)
    fr = {300: df[['t', 'o', 'h', 'l', 'c']].copy()}
    for g in (900, 3600, 14400, 86400):
        fr[g] = resample(df, g)
    return fr, df, pt
