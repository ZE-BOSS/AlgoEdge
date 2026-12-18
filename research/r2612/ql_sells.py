"""QL_DipBuy as it runs live (NY-session bars), plus the mirrored sell ("rip-sell"): IBS > 0.8 / cumulative RSI(2) > 165 /
3 higher closes, below SMA(n); exit at the first close below the 5-session average, after 10 sessions or at a 10% stop.
P&L in % of price at 1x notional after spread and swap. Jan-Oct 2026."""
import sys, os, json, numpy as np, pandas as pd
from types import SimpleNamespace
from common import load_m5, cost_for, ROOT
from dipbuy_null import sessions, summ
sys.path.insert(0, ROOT)
from backend.strategies.strategy_roboquant.engine_quant import dipbuy_signals

def run(H, L, C, cost_pct, side, sma, swap):
    p = SimpleNamespace(sma_days=sma, ibs_below=0.2, use_cum_rsi=True, cum_rsi_below=35.0, use_down_days=True, down_days=3)
    if side == 1: sig = dipbuy_signals(H, L, C, p)
    else:
        sig = dipbuy_signals(-L, -H, -C, p)        # mirror: highs become lows
    out = []; i = 0; T = []
    while i < len(C):
        if not sig[i]: i += 1; continue
        e = C[i]; stop = e * (0.9 if side == 1 else 1.1); x = None
        for j in range(i + 1, min(len(C), i + 11)):
            if (L[j] <= stop) if side == 1 else (H[j] >= stop): x = (j, stop); break
            m5 = C[j - 4:j + 1].mean()
            if (C[j] > m5) if side == 1 else (C[j] < m5): x = (j, C[j]); break
        if x is None:
            j = min(len(C) - 1, i + 10)
            if j == i: break
            x = (j, C[j])
        j, px = x
        out.append(side * 100 * (px / e - 1) - cost_pct - 100 * swap * (j - i) / 365); T.append(i)
        i = j + 1
    return np.array(out), T

res = {}
for sym in sys.argv[1:]:
    df, pt = load_m5(sym); s = sessions(df.t.values, df.h.values, df.l.values, df.c.values)
    H, L, C = s.h.values, s.l.values, s.c.values
    cost_pct = 100 * cost_for(sym, df, pt) / float(np.median(df.c.values)); swap = float(sym.split('_')[1]) / 1000
    r = {}
    for sma in (200, 50, 20):
        b, tb = run(H, L, C, cost_pct, 1, sma, swap); se, ts = run(H, L, C, cost_pct, -1, sma, swap)
        r[f'sma{sma}'] = dict(buy=summ(b), sell=summ(se))
    res[sym] = r; print(sym, json.dumps(r), flush=True)
json.dump(res, open('out/lab/ql_sells.json', 'w'), indent=1)
