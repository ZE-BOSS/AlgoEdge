"""Crash / Boom: the live DriftJumpAlpha idea (ride the grind between spikes) and variants, real data vs a
shuffled-bar null (the same 5m bars in random order: identical drift, spikes and costs, no time structure).
Crash grinds UP with DOWN spikes (Setup A = BUY); Boom grinds DOWN with UP spikes (Setup A = SELL)."""
import sys, os, json, numpy as np, pandas as pd
from common import load_m5, cost_for, stats, sim_path, C
from data import resample
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'out')
GAP = os.getenv('GAP', '1') == '1'

def ema(x, n): return pd.Series(x).ewm(span=n, adjust=False).mean().values

def dja_signals(o, h, l, c, side, sep=0.2, pull=1.0, cool=5, k_spike=3.0):
    """side=+1 Crash (buy the grind), -1 Boom (sell the grind). Signal at bar close."""
    df = pd.DataFrame({'h': h, 'l': l, 'c': c}); A = C.atr(df)
    f, s = ema(c, 20), ema(c, 50)
    spike = (side == 1) & ((o - l) > k_spike * A) | (side == -1) & ((h - o) > k_spike * A)
    since = np.full(len(c), 10 ** 6); last = -10 ** 6
    for i in range(len(c)):
        if spike[i]: last = i
        since[i] = i - last
    reg = (side * (f - s) > sep * A)
    near = np.abs(c - f) <= pull * A
    candle = (side * (c - o) > 0)
    sig = reg & near & candle & (since >= cool)
    sig[:60] = False
    return sig, A

def sim_gap(arr, k0, e, side, stop, tgt, cost, hold):
    """Single target, no BE. A stop hit inside a SPIKE bar fills at the spike's end (the bar's extreme), not at the
    stop: on Crash/Boom a spike is one jump that gaps through stops."""
    o, h, l, c, t = arr
    r = side * (e - stop) + cost / 2
    en = min(len(c), k0 + 1 + hold)
    for i in range(k0 + 1, en):
        if side == 1 and l[i] <= stop:
            px = l[i] if (o[i] - l[i]) > 0.5 * (e - stop) else stop
            return (px - e - cost) / r, i
        if side == -1 and h[i] >= stop:
            px = h[i] if (h[i] - o[i]) > 0.5 * (stop - e) else stop
            return (e - px - cost) / r, i
        if (side == 1 and h[i] >= tgt) or (side == -1 and l[i] <= tgt):
            return (side * (tgt - e) - cost) / r, i
    return (side * (c[en - 1] - e) - cost) / r, en - 1

def run_grid(o, h, l, c, t, side, cost):
    arr = (o, h, l, c, t); sig, A = dja_signals(o, h, l, c, side)
    idx = np.flatnonzero(sig); out = {}
    for slb in (1.5, 3.0, 5.0):
        lo20 = pd.Series(l).rolling(20).min().values; hi20 = pd.Series(h).rolling(20).max().values
        for tpR in (1.0, 2.0, 3.0, 5.0):
            for hold in (48, 288):
                R = []; busy = -1; day_n = {}
                for i in idx:
                    if i <= busy: continue
                    d = t[i] // 86400
                    if day_n.get(d, 0) >= 6: continue
                    e = c[i]; stop = (lo20[i] - slb * A[i]) if side == 1 else (hi20[i] + slb * A[i])
                    r = side * (e - stop)
                    if not np.isfinite(r) or r <= 0: continue
                    if GAP:
                        Rv, xi = sim_gap(arr, i, e, side, stop, e + side * tpR * (r + cost / 2), cost, hold)
                    else:
                        res = sim_path(arr, i, e, side, stop, [(1.0, e + side * tpR * (r + cost / 2))], cost, be_at=None, hold=hold)
                        if res is None: continue
                        Rv, xi = res[0], res[2]
                    R.append(Rv); busy = xi; day_n[d] = day_n.get(d, 0) + 1
                out[f'sl{slb}|tp{tpR}|h{hold}'] = R
    return out

def shuffled(o, h, l, c, seed):
    rng = np.random.default_rng(seed); n = len(c)
    ro, rh, rl, rc = np.r_[0, np.diff(np.log(c))][1:], np.log(h / o)[1:], np.log(l / o)[1:], np.log(c / o)[1:]
    gap = np.log(o[1:] / c[:-1])   # open vs previous close
    p = rng.permutation(n - 1)
    rh, rl, rc, gap = rh[p], rl[p], rc[p], gap[p]
    lc = np.empty(n); lo_ = np.empty(n); lc[0] = np.log(c[0]); lo_[0] = np.log(o[0])
    for i in range(1, n):
        lo_[i] = lc[i - 1] + gap[i - 1]; lc[i] = lo_[i] + rc[i - 1]
    H = np.exp(lo_ + np.r_[np.log(h[0] / o[0]), rh]); L = np.exp(lo_ + np.r_[np.log(l[0] / o[0]), rl])
    return np.exp(lo_), H, L, np.exp(lc)

if __name__ == '__main__':
    res = {}
    for sym in sys.argv[1:]:
        df, pt = load_m5(sym); cost = cost_for(sym, df, pt)
        o, h, l, c, t = df.o.values, df.h.values, df.l.values, df.c.values, df.t.values
        side = 1 if 'Crash' in sym else -1
        real = run_grid(o, h, l, c, t, side, cost)
        T = (t[-1] - t[0]) / 86400 / 365.25
        r = {'cost': cost, 'drift_per_yr_pct': round(100 * float(np.log(c[-1] / c[0]) / T), 1), 'real': {k: stats(v) for k, v in real.items()}, 'null': {}}
        nul = {k: [] for k in real}
        for sd in range(30):
            oo, hh, ll, cc = shuffled(o, h, l, c, 70 + sd)
            g = run_grid(oo, hh, ll, cc, t, side, cost)
            for k, v in g.items(): nul[k].append(float(np.sum(v)))
        r['null'] = {k: [round(float(q), 1) for q in np.percentile(v, [5, 50, 95])] for k, v in nul.items()}
        r['pctile'] = {k: round(float((np.array(nul[k]) < sum(real[k])).mean()), 2) for k in real}
        res[sym] = r; print(sym, 'done', flush=True)
        json.dump(res, open(os.path.join(OUT, 'crashboom_gap.json' if GAP else 'crashboom.json'), 'w'), indent=1)
