"""Direction of each volatility index in 2026, on the VOL PLAYBOOK definition (TradingView clock):
UP   = 4H EMA20 above 4H EMA50 AND yesterday's daily close above the daily EMA20
DOWN = the mirror; otherwise MIXED. Counts the changes of direction, how long each lasted, the share of time in each, and
how far price went during an UP or DOWN spell (in multiples of the 4H ATR) - i.e. what to expect once it turns.
Writes out/direction.json and report/direction_*.png."""
import os, json, numpy as np, pandas as pd
import matplotlib; matplotlib.use('Agg')
import matplotlib.pyplot as plt
from syn_strats import frames_tv, ema, htf_index, OUT
from common import C

SYMS = ['Volatility_10_(1s)_Index', 'Volatility_10_Index', 'Volatility_15_(1s)_Index', 'Volatility_25_Index', 'Volatility_25_(1s)_Index',
        'Volatility_50_(1s)_Index', 'Volatility_75_Index', 'Volatility_75_(1s)_Index', 'Volatility_90_(1s)_Index', 'Volatility_100_(1s)_Index',
        'Volatility_150_(1s)_Index']
REP = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'report')

def direction(fr):
    h4 = fr[14400]; c = h4.c.values; t = h4.t.values
    e20, e50 = ema(c, 20), ema(c, 50)
    d1 = fr[86400]; de = ema(d1.c.values, 20); kd = htf_index(t, d1.t.values, 86400)
    dtr = np.where(kd >= 0, np.sign(d1.c.values[np.maximum(kd, 0)] - de[np.maximum(kd, 0)]), 0)
    d = np.where((e20 > e50) & (dtr == 1), 1, np.where((e20 < e50) & (dtr == -1), -1, 0))
    d[:60] = 0
    return h4, d, C.atr(h4)

def spells(h4, d, A):
    """Spells of UP or DOWN, counted from the bar the direction turns until it turns the other way (MIXED bars inside a
    spell keep the last direction, as the chart label does)."""
    c = h4.c.values; h = h4.h.values; l = h4.l.values; t = h4.t.values
    last = 0; start = None; out = []
    for j in range(len(d)):
        if d[j] != 0 and d[j] != last:
            if last != 0 and start is not None:
                out.append((last, start, j))
            last, start = d[j], j
    if last != 0 and start is not None:
        out.append((last, start, len(d) - 1))
    rows = []
    for s, a, b in out:
        seg = slice(a, b + 1)
        best = (h[seg].max() - c[a]) if s == 1 else (c[a] - l[seg].min())
        rows.append(dict(s=int(s), days=(t[b] - t[a]) / 86400, run_atr=float(best / A[a]) if A[a] > 0 else np.nan,
                         t0=int(t[a]), net_pct=float((c[b] - c[a]) / c[a] * 100 * s)))
    return rows

res = {}
for sym in SYMS:
    fr, df, pt = frames_tv(sym)
    h4, d, A = direction(fr)
    sp = spells(h4, d, A)
    sd = pd.DataFrame(sp)
    first, lastc = h4.c.values[60], h4.c.values[-1]
    res[sym] = dict(changes=len(sp), up_pct=round(float((d == 1).mean() * 100), 0), down_pct=round(float((d == -1).mean() * 100), 0),
                    med_days=round(float(sd.days.median()), 1), mean_days=round(float(sd.days.mean()), 1),
                    med_run_atr=round(float(sd.run_atr.median()), 1), share_run_2atr=round(float((sd.run_atr >= 2).mean() * 100), 0),
                    chg_pct=round(float((lastc / first - 1) * 100), 1), last=int(d[d != 0][-1]) if (d != 0).any() else 0,
                    t0=str(pd.to_datetime(h4.t.values[60], unit='s').date()), t1=str(pd.to_datetime(h4.t.values[-1], unit='s').date()))
    print(sym, res[sym], flush=True)
    if sym in ('Volatility_10_(1s)_Index', 'Volatility_90_(1s)_Index', 'Volatility_25_Index'):
        tt = pd.to_datetime(h4.t.values, unit='s'); c = h4.c.values
        fig, ax = plt.subplots(figsize=(7.4, 2.5))
        ax.plot(tt, c, color='#191919', lw=0.8)
        for j0 in range(60, len(d)):
            pass
        # shade spells
        lastd = 0; a = 60
        for j in range(60, len(d) + 1):
            dj = d[j] if j < len(d) else None
            if j == len(d) or (dj != 0 and dj != lastd):
                if lastd != 0:
                    ax.axvspan(tt[a], tt[min(j, len(d) - 1)], color='#008a17' if lastd == 1 else '#ec4647', alpha=0.12, lw=0)
                if j < len(d): lastd, a = dj, j
        import matplotlib.dates as mdates
        ax.xaxis.set_major_formatter(mdates.DateFormatter('%b'))
        ax.set_title(sym.replace('Volatility_', 'V').replace('_Index', '').replace('_', ' ') + ': direction in 2026 (green = UP, red = DOWN)', loc='left', fontsize=10.5)
        ax.grid(axis='x', visible=False); ax.margins(x=0.01)
        fig.savefig(os.path.join(REP, f"direction_{sym.split('_')[1]}{'s' if '(1s)' in sym else ''}.png"), dpi=200, bbox_inches='tight'); plt.close(fig)
json.dump(res, open(os.path.join(OUT, 'direction.json'), 'w'), indent=1)
