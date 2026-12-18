"""How close is the 5-minute-bar replay to a tick-by-tick replay? A 1-second price series with V90 (1s)'s volatility,
replayed tick by tick and again from its own 5-minute bars, same settings."""
import numpy as np, pandas as pd
from scalp_syn import sim, build_path
rng = np.random.default_rng(7)
days = 60; n = days * 86400
sig = 0.9 / np.sqrt(365 * 86400)
lp = np.log(20000) + np.cumsum(rng.standard_normal(n) * sig - sig * sig / 2)
px = np.exp(lp); t = 1.77e9 + np.arange(n, dtype=float)
g = (np.arange(n) // 300)
df = pd.DataFrame({'g': g, 'p': px}).groupby('g').p.agg(['first', 'max', 'min', 'last'])
tb = 1.77e9 + df.index.values * 300.0
A5 = float(np.median(df['max'] - df['min'])); half = 4.1873 / 2
print('A5', round(A5, 2))
rows = []
for k in (0.25, 0.5, 1.0, 2.0):
    step = k * A5
    bp = build_path(tb, df['first'].values, df['max'].values, df['min'].values, df['last'].values, step / 4)
    for m in (2, 4, 8):
        for lv in (5, 20):
            args = (lv, step, 1.2 * step, m * step, m * step, 0.0, step / 10, False, 0.0, 0.1, 1e9, 0, -1, 86400.0)
            a = sim(t, px, half, *args); b = sim(bp[0], bp[1], half, *args)
            rows.append(dict(k=k, m=m, lv=lv, tick_net=round(a[0][:, 1].sum(), 1), bar_net=round(b[0][:, 1].sum(), 1),
                             tick_n=len(a[0]), bar_n=len(b[0])))
d = pd.DataFrame(rows); print(d.to_string()); print('corr', round(d.tick_net.corr(d.bar_net), 3))
d.to_csv('out/scalp/calib.csv', index=False)
