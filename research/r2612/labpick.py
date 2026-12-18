import pandas as pd, numpy as np
pd.set_option('display.width', 260); pd.set_option('display.max_columns', 40); pd.set_option('display.max_rows', 500)
G = pd.read_pickle('out/lab/all.pkl')
syn = G.sym.str.startswith('Vol')
ycols = [f'y{y}' for y in range(2022, 2027)]
def years_ok(r):
    if r.sym.startswith('Vol'): return True
    vals = [r[c] for c in ycols if not pd.isna(r[c])]
    yrs = [c for c in ycols if not pd.isna(r[c])]
    if r.sym.startswith('US_'): vals = [r[c] for c in ['y2024', 'y2025', 'y2026']]
    neg = sum(1 for v in vals if v < 0)
    return neg <= (0 if r.sym.startswith('US_') else 1)
def pick(G, min_wk=2.0, fam=0.5):
    c = G[(G.n >= 30) & (G.per_wk >= min_wk) & (G.isR > 0) & (G.oosR > 0) & (G.fam_both >= fam)].copy()
    c = c[c.apply(years_ok, axis=1)]
    return c.sort_values('score', ascending=False)
if __name__ == '__main__':
    P = pick(G)
    cols = ['E', 'trig', 'zone', 'filt', 'exit', 'n', 'per_wk', 'win', 'avgR', 'totR', 'ddR', 'isR', 'oosR', 'usd', 'dd_usd', 'risk_usd', 'streak', 'fam_both', 'r26'] + ycols
    for s in sorted(G.sym.unique()):
        p = P[P.sym == s]
        print(f'== {s}: {len(p)} pass')
        if len(p): print(p.head(4)[cols].to_string())
    P.to_pickle('out/lab/picks.pkl')
