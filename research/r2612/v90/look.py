"""Charts of Volatility 90 (1s) with round-number levels, to look at the trends and the retests."""
import sys, numpy as np, pandas as pd, matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
SP = '/tmp/claude-0/-home-claude-algoedge/97e8139e-409d-5f20-a17c-a32cee9eb36d/scratchpad'
h1 = pd.read_parquet(SP + '/v90/h1.parquet')
def rs(df, rule):
    x = df.set_index(pd.to_datetime(df.t, unit='s')).resample(rule).agg({'o': 'first', 'h': 'max', 'l': 'min', 'c': 'last'}).dropna()
    return x
def candles(ax, x, w):
    up = x.c >= x.o
    ax.vlines(x.index, x.l, x.h, color=np.where(up, '#26a69a', '#ef5350'), lw=0.6)
    ax.bar(x.index[up], (x.c - x.o)[up], w, x.o[up], color='#26a69a')
    ax.bar(x.index[~up], (x.o - x.c)[~up], w, x.c[~up], color='#ef5350')
def draw(x, w, step, fn, title):
    fig, ax = plt.subplots(figsize=(16, 7))
    candles(ax, x, w)
    lo, hi = x.l.min(), x.h.max()
    for L in np.arange(np.floor(lo / step) * step, hi + step, step):
        ax.axhline(L, color='#f0b90b' if L % (step * 2) == 0 else '#888', lw=0.8 if L % (step * 2) == 0 else 0.5, ls='-' if L % (step * 2) == 0 else '--', alpha=0.8)
        ax.text(x.index[0], L, f'{L:,.0f}', fontsize=7, color='#666', va='bottom')
    ax.set_title(title); ax.grid(alpha=0.15)
    fig.tight_layout(); fig.savefig(fn, dpi=80); plt.close(fig)
d = rs(h1, '1D')
draw(d, 0.7, 2500, SP + '/v90/daily.png', 'V90 (1s) daily, Feb 2025 - Dec 2026, lines every 2,500 (gold = every 5,000)')
h4 = rs(h1[h1.t >= pd.Timestamp('2026-07-01').timestamp()], '4h')
draw(h4, 0.12, 1000, SP + '/v90/h4_h2.png', 'V90 (1s) 4H, Jul - Dec 2026, lines every 1,000 (gold = every 2,000)')
h4b = rs(h1[(h1.t >= pd.Timestamp('2025-02-01').timestamp()) & (h1.t < pd.Timestamp('2025-08-01').timestamp())], '4h')
draw(h4b, 0.12, 1000, SP + '/v90/h4_2025.png', 'V90 (1s) 4H, Feb - Jul 2025, lines every 1,000')
print(len(d), len(h4))
