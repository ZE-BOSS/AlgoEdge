import sys, json, numpy as np, pandas as pd, matplotlib
matplotlib.use('Agg'); import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle
from core import load_m5, resample, SYMS

def candles(ax, df, w):
    for x, r in zip(df.time.values, df.itertuples()):
        col = '#26a69a' if r.close >= r.open else '#ef5350'
        ax.plot([x, x], [r.low, r.high], color=col, lw=0.6)
        ax.add_patch(Rectangle((x - w * 0.35, min(r.open, r.close)), w * 0.7, abs(r.close - r.open) or 1e-9, color=col))

def box(ax, t0, t1, a, b, col, alpha=0.2):
    ax.add_patch(Rectangle((t0, min(a, b)), t1 - t0, abs(b - a), color=col, alpha=alpha))

def show(m5, tr, out, title):
    h1 = resample(m5, 3600)
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(18, 6.5))
    s0 = tr['t_zone'] - 5 * 86400; s1 = tr['t_out'] + 86400
    d = h1[(h1.time >= s0) & (h1.time <= s1)]; candles(a1, d, 3600)
    box(a1, tr['t_zone'], tr['t_tap'], *tr['zone'], 'blue')
    for k, c in (('E', 'k'), ('SL', 'r'), ('TP', 'g')): a1.axhline(tr[k], color=c, lw=0.7, ls='--')
    a1.axvline(tr['t_in'], color='orange', lw=0.8); a1.axvline(tr['t_out'], color='purple', lw=0.8)
    a1.set_title(f"1H  {title}")
    s0 = tr['t_tap'] - 6 * 3600; s1 = max(tr['t_out'] + 3600, tr['t_choch'] + 4 * 3600)
    s1 = min(s1, tr['t_tap'] + 3 * 86400)
    d = m5[(m5.time >= s0) & (m5.time <= s1)]; candles(a2, d, 300)
    box(a2, s0, s1, *tr['zone'], 'blue', 0.12)
    box(a2, tr['t_choch'] - 3600, s1, *tr['ob'], 'orange', 0.3)
    a2.axhline(tr['choch'], color='k', lw=0.6, ls=':')
    a2.axvline(tr['t_choch'], color='k', lw=0.6, ls=':')
    for k, c in (('E', 'k'), ('SL', 'r'), ('TP', 'g')): a2.axhline(tr[k], color=c, lw=0.7, ls='--')
    a2.axvline(tr['t_in'], color='orange', lw=0.8); a2.axvline(tr['t_out'], color='purple', lw=0.8)
    lo = min(d.low.min(), tr['SL']); hi = max(d.high.max(), min(tr['TP'], d.high.max() * 1.0))
    a2.set_ylim(min(lo, tr['SL']) * 0.999, max(d.high.max(), tr['E']) * 1.001)
    a2.set_title(f"5m  tap->CHoCH->OB  d={tr['d']} {tr['kind']} r={tr['r']:.2f} {tr['why']}")
    for a in (a1, a2):
        ticks = a.get_xticks(); a.set_xticklabels([pd.to_datetime(x, unit='s').strftime('%m-%d %H:%M') for x in ticks], fontsize=7)
    plt.tight_layout(); plt.savefig(out, dpi=70); plt.close()

if __name__ == '__main__':
    import v1
    s = SYMS[int(sys.argv[1])]; P = json.loads(sys.argv[2]); idx = [int(x) for x in sys.argv[3].split(',')]
    m5 = load_m5(s); tr = v1.run(m5, s, P)
    for k in idx:
        show(m5, tr[k], f'/tmp/claude-0/-home-claude-algoedge/97e8139e-409d-5f20-a17c-a32cee9eb36d/scratchpad/smc_{k}.png', s)
