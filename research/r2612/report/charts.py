import json, pickle, glob, os, sys
import numpy as np, pandas as pd
import matplotlib; matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
HERE = os.path.dirname(os.path.abspath(__file__)); R = os.path.dirname(HERE); FX = os.path.join(os.path.dirname(R), 'wickwall_fx', 'out')
B, O, A, Y, G, RED, INK, MUT, GRID = '#257de0', '#f47230', '#00b894', '#f2a600', '#008a17', '#ec4647', '#191919', '#666666', '#e6e6e6'
plt.rcParams.update({'font.family': 'DejaVu Sans', 'font.size': 10, 'axes.edgecolor': '#bbbbbb', 'axes.labelcolor': MUT, 'xtick.color': MUT,
                     'ytick.color': MUT, 'axes.spines.top': False, 'axes.spines.right': False, 'axes.grid': True, 'grid.color': GRID,
                     'grid.linewidth': 0.8, 'axes.axisbelow': True, 'axes.titlesize': 11.5, 'axes.titleweight': 'bold', 'axes.titlecolor': INK,
                     'axes.titlelocation': 'left', 'legend.frameon': False})
def save(fig, name):
    fig.savefig(os.path.join(HERE, name), dpi=200, bbox_inches='tight'); plt.close(fig)

# 1. cost as a share of the stop
mk = ['AUDUSD', 'GBPUSD', 'EURUSD', 'GBPJPY', 'Gold', 'US Tech 100']; pc = [31.6, 25.2, 21.8, 21.3, 14.0, 7.3]
fig, ax = plt.subplots(figsize=(6.4, 2.6))
bars = ax.barh(mk, pc, color=[RED]*4 + [Y, G], height=0.55)
for b, v in zip(bars, pc): ax.text(v + 0.6, b.get_y() + b.get_height()/2, f'{v:.0f}%', va='center', color=INK, fontsize=9.5)
ax.set_xlabel('Spread + slippage as % of a typical WICKWALL stop'); ax.grid(axis='y', visible=False); ax.set_xlim(0, 37)
ax.set_title('Every forex trade pays a fifth to a third of its risk in costs')
save(fig, 'costs.png')

# 2. forex gross vs net (P1 gold-style, one TP at zone, and shipped split)
gross = json.load(open(os.path.join(FX, 'fx_gross.json')))
net = pd.concat([pd.read_csv(os.path.join(FX, f)) for f in ['fx_results_GBPJPY_EURUSD.csv', 'fx_results_GBPUSD_AUDUSD.csv']])
pairs = ['GBPJPY', 'EURUSD', 'GBPUSD', 'AUDUSD']
def netavg(s, p, x):
    r = net[(net.sym == s) & net.profile.str.startswith(p) & net.exit.str.startswith(x)].iloc[0]
    return (r.is_tot + r.oos_tot) / (r.is_n + r.oos_n)
fig, axs = plt.subplots(1, 2, figsize=(7.4, 2.7), sharey=True)
for ax, (x, ttl) in zip(axs, [('X0', 'Shipped exits'), ('X2', 'One TP at the next zone')]):
    g = [gross[f'{s}|P1|{x}']['avg'] for s in pairs]; n = [netavg(s, 'P1', x) for s in pairs]
    xi = np.arange(4); ax.bar(xi - 0.18, g, 0.34, color=B, label='Before costs'); ax.bar(xi + 0.18, n, 0.34, color=O, label='After costs')
    ax.axhline(0, color='#888', lw=0.8); ax.set_xticks(xi, pairs); ax.set_title(ttl, fontsize=10); ax.grid(axis='x', visible=False)
axs[0].set_ylabel('Average R per trade'); axs[0].legend(loc='lower left', fontsize=9)
fig.suptitle('Forex: the zones have a small edge before costs; the spread takes all of it', x=0.01, ha='left', fontweight='bold', fontsize=11.5, color=INK)
fig.tight_layout(); save(fig, 'fx_gross_net.png')

# 3. exits equity curves gold and US Tech
def curve(ax, sym, keys, labels, colors, title):
    d = pickle.load(open(os.path.join(FX, f'v2exits_{sym}.pkl'), 'rb')); ends = []
    for k, lab, c in zip(keys, labels, colors):
        k2 = [x for x in d if x.startswith(k)][0]; tr = d[k2]
        t = pd.to_datetime([x['t'] for x in tr], unit='s'); eq = np.cumsum([x['R'] for x in tr])
        ax.plot(t, eq, color=c, lw=2, label=lab); ends.append((eq[-1], t[-1]))
    ends.sort()
    for i, (v, tt) in enumerate(ends):
        y = v if i == 0 or v - ends[i-1][0] > 7 else ends[i-1][0] + 7
        ends[i] = (y, tt); ax.text(tt, y, f'  {v:+.0f}R', color=INK, va='center', fontsize=9)
    ax.axhline(0, color='#888', lw=0.8); ax.set_title(title); ax.set_ylabel('Cumulative R')
    ax.xaxis.set_major_locator(mdates.YearLocator()); ax.xaxis.set_major_formatter(mdates.DateFormatter('%Y')); ax.legend(loc='upper center', fontsize=8.6, bbox_to_anchor=(0.5, -0.12), ncol=2)
fig, ax = plt.subplots(figsize=(7.2, 2.9))
curve(ax, 'US_Tech_100', ['X0', 'X4', 'X3'], ['Shipped: 50% TP1, BE, 50% to zone', 'Smart: 1 TP at zone, BE +1R, out on opposite setup', '1 TP at zone, BE +1R'], [MUT, B, A],
      'US Tech 100, Jan 2024 - Sep 2026: your exit idea beats the shipped split')
ax.set_xlim(right=pd.Timestamp('2026-12-31')); save(fig, 'nas_exits.png')
fig, ax = plt.subplots(figsize=(7.2, 2.9))
curve(ax, 'XAUUSD', ['X0', 'X2', 'X4'], ['Shipped: 50% TP1, BE, 50% to zone', 'One TP at the next zone, nothing else', 'Smart: 1 TP, BE +1R, out on opposite setup'], [MUT, B, A],
      'Gold, Oct 2021 - Sep 2026: the shipped rules lost before 2026')
ax.axvspan(pd.Timestamp('2026-01-01'), pd.Timestamp('2026-09-30'), color='#f2a600', alpha=0.12, lw=0)
ax.text(pd.Timestamp('2026-01-20'), 10, 'the year\nv2 was\nfitted on', fontsize=8, color=MUT, va='bottom')
ax.set_xlim(right=pd.Timestamp('2027-06-30')); save(fig, 'gold_exits.png')

# 4. zone respect real vs random walk
rows = []
for f in sorted(glob.glob(os.path.join(R, 'out', 'null_*.json'))):
    r = json.load(open(f)); nz = np.array(r['null_zone'])
    rows.append((r['sym'].replace('Volatility_', 'V').replace('_Index', '').replace('_(1s)', ' (1s)'), r['real_zone'][0], np.percentile(nz, 5), np.percentile(nz, 50), np.percentile(nz, 95)))
rows.sort(key=lambda x: x[0])
fig, ax = plt.subplots(figsize=(6.6, 2.7))
y = np.arange(len(rows))
ax.hlines(y, [r[2]*100 for r in rows], [r[4]*100 for r in rows], color='#c9c9c9', lw=9, label='Random walk, same volatility (5-95% of 40 runs)')
ax.scatter([r[1]*100 for r in rows], y, color=B, s=60, zorder=3, label='Real index', edgecolor='white', linewidth=2)
for yi, r in zip(y, rows): ax.text(r[4]*100 + 0.8, yi, f'real {r[1]*100:.0f}%', va='center', fontsize=9, color=INK)
ax.set_yticks(y, [r[0] for r in rows]); ax.set_xlabel('How often price turned 1 ATR at a 4H zone before breaking 1 ATR through (%)')
ax.set_xlim(45, 78); ax.grid(axis='y', visible=False); ax.legend(loc='lower right', fontsize=8.5, bbox_to_anchor=(1, -0.3), ncol=2)
ax.set_title('Volatility indices "respect" 4H zones exactly as often as pure noise does')
save(fig, 'zone_respect.png')

# 5. dipbuy V90 null distribution
d = json.load(open(glob.glob(os.path.join(R, 'out', 'dipbuy_Volatility_90*.json'))[0]))
v = d['Volatility_90_(1s)_Index']; w = v['rw_5yr']
fig, ax = plt.subplots(figsize=(6.6, 1.9))
q = v['sma50']['null_tot_pct_q']
ax.hlines(0, q[0], q[4], color='#d0d0d0', lw=14); ax.hlines(0, q[1], q[3], color='#9fb9d9', lw=14)
ax.scatter([q[2]], [0], color=MUT, s=30, zorder=3); ax.scatter([v['sma50']['real']['tot_pct']], [0], color=O, s=90, zorder=4, edgecolor='white', linewidth=2)
ax.text(v['sma50']['real']['tot_pct'], 0.1, f"V90 (1s), Jan-Sep 2026: {v['sma50']['real']['tot_pct']:+.0f}%", ha='center', fontsize=9, color=INK)
ax.text(q[0], -0.17, f'{q[0]:+.0f}%', ha='center', fontsize=8.5, color=MUT); ax.text(q[4], -0.17, f'{q[4]:+.0f}%', ha='center', fontsize=8.5, color=MUT)
ax.text(q[2], -0.17, 'median', ha='center', fontsize=8.5, color=MUT)
ax.set_ylim(-0.32, 0.3); ax.set_yticks([]); ax.grid(False); ax.spines['left'].set_visible(False)
ax.set_xlabel('Dip-buy return over the same 9 months, % of price at 1x size (light band 5-95%, dark band 25-75% of 100 random walks)')
ax.set_title('The dip-buy result sits inside what random walks produce')
save(fig, 'dipbuy.png')

# 6. crash/boom: real vs shuffled for DJA-like cell, gap fills
cb = json.load(open(os.path.join(R, 'out', 'crashboom_gap.json'))); k = 'sl1.5|tp5.0|h288'
syms = list(cb); y = np.arange(len(syms))
fig, ax = plt.subplots(figsize=(6.6, 2.8))
ax.hlines(y, [cb[s]['null'][k][0] for s in syms], [cb[s]['null'][k][2] for s in syms], color='#c9c9c9', lw=9, label='Same bars in random order (5-95%)')
ax.scatter([cb[s]['real'][k]['tot'] for s in syms], y, color=B, s=60, zorder=3, edgecolor='white', linewidth=2, label='Real order')
ax.axvline(0, color='#888', lw=0.8)
ax.set_yticks(y, [s.replace('_Index', '').replace('_', ' ') for s in syms]); ax.set_xlabel('Total R, Jan-Sep 2026 (ride the grind, stop 1.5 ATR past the swing, 5R, spikes gap through stops)')
ax.grid(axis='y', visible=False); ax.legend(loc='lower right', fontsize=8.5, bbox_to_anchor=(1, -0.3), ncol=2)
ax.set_title('Crash/Boom: timing adds nothing; the result is the index\'s drift that year')
save(fig, 'crashboom.png')

# 7. IB stats
ib = json.load(open(os.path.join(R, 'out', 'ib_stats.json')))
lab = {'US_Tech_100': 'US Tech 100', 'US_SP_500': 'US SP 500', 'XAUUSD': 'Gold'}
fig, ax = plt.subplots(figsize=(6.6, 2.5))
xi = np.arange(3)
ax.bar(xi - 0.2, [x['p_ib_one_side']*100 for x in ib], 0.38, color=B, label='First-hour range broken (one side)')
ax.bar(xi + 0.2, [x['p_on_touched']*100 for x in ib], 0.38, color=A, label='Overnight high or low touched in NY')
for i, x in enumerate(ib):
    ax.text(i - 0.2, x['p_ib_one_side']*100 + 1, f"{x['p_ib_one_side']*100:.0f}%", ha='center', fontsize=9)
    ax.text(i + 0.2, x['p_on_touched']*100 + 1, f"{x['p_on_touched']*100:.0f}%", ha='center', fontsize=9)
ax.set_xticks(xi, [lab[x['sym']] for x in ib]); ax.set_ylim(60, 104); ax.set_ylabel('% of days'); ax.grid(axis='x', visible=False)
ax.legend(loc='lower left', fontsize=8.5); ax.set_title('Morad Askar\'s statistics hold on Deriv data (claimed 98% / 97.6%)')
save(fig, 'ib.png')

# 8. SLP pooled avg R
s2 = pd.read_csv(os.path.join(R, 'out', 'slp2.csv'))
sub = s2[(s2.exit == '3R') & s2.variant.str.startswith('A')]
groups = ['FX', 'Gold', 'US Tech', 'Vol (1s)']; scales = [('scalp 1H>15m>5m', '5m scalp', B), ('intraday 4H>1H>15m', '15m intraday', O), ('swing D>4H>1H', '1H swing', A)]
fig, ax = plt.subplots(figsize=(6.8, 2.7)); xi = np.arange(4)
for j, (sc, nm, c) in enumerate(scales):
    vals = [sub[(sub.group == g) & (sub.scale == sc)].avg.values[0] for g in groups]
    ns = [sub[(sub.group == g) & (sub.scale == sc)].n.values[0] for g in groups]
    bb = ax.bar(xi + (j - 1) * 0.26, vals, 0.24, color=c, label=nm)
ax.axhline(0, color='#888', lw=0.8); ax.set_xticks(xi, groups); ax.set_ylabel('Average R per trade (3R target)'); ax.grid(axis='x', visible=False)
ax.legend(fontsize=8.5, loc='upper left'); ax.set_title('SLP as taught (double-BOS order block + inducement + bias + shift), after costs')
save(fig, 'slp.png')
print('ok')
