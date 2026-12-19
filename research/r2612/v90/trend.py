"""Trend systems on V90 (1s), Feb 2025 - Dec 2026, on H1 bars (signals on 4H or daily closes, stops checked every
hour). Results in R (risk = initial stop distance) after a round-trip cost of 6 index points."""
import numpy as np, pandas as pd, itertools, sys
SP = '/tmp/claude-0/-home-claude-algoedge/97e8139e-409d-5f20-a17c-a32cee9eb36d/scratchpad'
h1 = pd.read_parquet(SP + '/v90/h1.parquet')
COST = 6.0
HALVES = [('2025H1', '2025-01-01', '2025-07-01'), ('2025H2', '2025-07-01', '2026-01-01'), ('2026H1', '2026-01-01', '2026-07-01'), ('2026H2', '2026-07-01', '2027-01-01')]

def bars(rule, shift_h=0):
    x = h1.copy()
    x['g'] = ((x.t + shift_h * 3600) // rule) * rule - shift_h * 3600
    g = x.groupby('g').agg(o=('o', 'first'), h=('h', 'max'), l=('l', 'min'), c=('c', 'last'), last=('t', 'max'))
    return g.reset_index().rename(columns={'g': 't'})

def ema(x, n):
    return pd.Series(x).ewm(span=n, adjust=False).mean().values

def atr(b, n=14):
    pc = np.r_[np.nan, b.c.values[:-1]]
    tr = np.nanmax(np.c_[b.h - b.l, np.abs(b.h - pc), np.abs(b.l - pc)], axis=1)
    return pd.Series(tr).ewm(alpha=1 / n, adjust=False).mean().values

def run(signals, trail_k, tp_r=None, part=None, be_at=None, max_h=None):
    """signals: list of (time_ready (epoch when the signal bar closed), side, entry_ref, stop, atr_at_signal).
    Entry at the next H1 open after time_ready. Exit: stop (initial, then trailing trail_k*atr from the best price
    when trail_k), optional tp_r target, part = fraction closed at 1R (rest trails), be_at = move stop to entry at
    +be_at R, max_h = hours. One trade at a time."""
    T, O, H, L, C = (h1[k].values for k in ('t', 'o', 'h', 'l', 'c'))
    trades = []
    i = 0
    for (tr_, s, _ref, stop, a) in signals:
        j = np.searchsorted(T, tr_)            # the first H1 bar opening at/after the signal bar closed
        if j >= len(T) or j < i:
            continue
        e = O[j] + s * COST / 2
        r = s * (e - stop)
        if r <= 0:
            continue
        sl, best, done_part, pnl_part, k = stop, e, False, 0.0, j
        res = None
        while k < len(T):
            hi, lo = H[k], L[k]
            # stop first (conservative), then target / partial
            if (s == 1 and lo <= sl) or (s == -1 and hi >= sl):
                px = min(sl, O[k]) if s == 1 else max(sl, O[k])
                res = (px, 'stop'); break
            if part and not done_part and s * ((hi if s == 1 else lo) - e) >= r:
                done_part, pnl_part = True, part * 1.0
                if be_at is None:
                    sl = e if s * (e - sl) > 0 else sl
            if tp_r and s * ((hi if s == 1 else lo) - e) >= tp_r * r:
                res = (e + s * tp_r * r, 'tp'); break
            if be_at and s * ((hi if s == 1 else lo) - e) >= be_at * r and s * (e - sl) > 0:
                sl = e
            best = max(best, hi) if s == 1 else min(best, lo)
            if trail_k:
                ns = best - s * trail_k * a
                if s * (ns - sl) > 0:
                    sl = ns
            if max_h and k - j >= max_h:
                res = (C[k], 'time'); break
            k += 1
        if res is None:
            res, k = (C[-1], 'end'), len(T) - 1
        R = s * (res[0] - e) / r
        R = pnl_part + (1 - part) * R if (part and done_part) else R
        trades.append((T[j], T[k], s, R, res[1]))
        i = k + 1
    return pd.DataFrame(trades, columns=['t_in', 't_out', 's', 'R', 'how'])

def summary(tr):
    if not len(tr):
        return {}
    eq = tr.R.cumsum(); dd = (eq.cummax() - eq).max()
    out = {'n': len(tr), 'win': round((tr.R > 0).mean() * 100, 1), 'avgR': round(tr.R.mean(), 3), 'totR': round(tr.R.sum(), 1),
           'ddR': round(dd, 1), 'maxR': round(tr.R.max(), 1)}
    for name, a, b in HALVES:
        x = tr[(tr.t_in >= pd.Timestamp(a).timestamp()) & (tr.t_in < pd.Timestamp(b).timestamp())]
        out[name] = round(x.R.sum(), 1)
    return out

def donchian(b, n, both=True):
    hh = b.h.rolling(n).max().shift(1).values; ll = b.l.rolling(n).min().shift(1).values
    a = atr(b); sig = []
    for i in range(n + 15, len(b)):
        if b.c.values[i] > hh[i]:
            sig.append((b['last'].values[i] + 3600, 1, b.c.values[i], b.c.values[i] - 2 * a[i], a[i]))
        elif both and b.c.values[i] < ll[i]:
            sig.append((b['last'].values[i] + 3600, -1, b.c.values[i], b.c.values[i] + 2 * a[i], a[i]))
    return sig

def ema_pullback(b, d, fast=20, slow=50):
    """Daily trend (EMA20 vs EMA50 of daily closes, yesterday's), 4H candle dips to its EMA20 and closes back on the
    trend side: enter; stop below the candle's low - 0.5 ATR."""
    e20 = ema(b.c.values, fast); a = atr(b)
    dd = d.copy(); dd['up'] = ema(dd.c.values, 20) > ema(dd.c.values, 50)
    dd['dn'] = ema(dd.c.values, 20) < ema(dd.c.values, 50)
    day_t = dd.t.values
    sig = []
    for i in range(60, len(b)):
        k = np.searchsorted(day_t, b.t.values[i], side='right') - 2       # yesterday's daily trend
        if k < 50:
            continue
        up, dn = dd.up.values[k], dd.dn.values[k]
        if up and b.l.values[i] <= e20[i] < b.c.values[i] and b.c.values[i] > b.o.values[i]:
            sig.append((b['last'].values[i] + 3600, 1, b.c.values[i], b.l.values[i] - 0.5 * a[i], a[i]))
        elif dn and b.h.values[i] >= e20[i] > b.c.values[i] and b.c.values[i] < b.o.values[i]:
            sig.append((b['last'].values[i] + 3600, -1, b.c.values[i], b.h.values[i] + 0.5 * a[i], a[i]))
    return sig

def break_retest(b, d, n=20, tol=0.25, wait=12):
    """In the daily trend: a 4H close breaks the last n-bar high (the level); within `wait` 4H bars price comes back to
    the level (low within tol*ATR of it) and a 4H candle closes back above it: enter; stop = level - 1 ATR."""
    hh = b.h.rolling(n).max().shift(1).values; ll = b.l.rolling(n).min().shift(1).values
    a = atr(b)
    dd = d.copy(); up_d = ema(dd.c.values, 20) > ema(dd.c.values, 50); dn_d = ema(dd.c.values, 20) < ema(dd.c.values, 50)
    day_t = dd.t.values
    sig, i = [], n + 15
    C, Hh, Ll = b.c.values, b.h.values, b.l.values
    while i < len(b):
        k = np.searchsorted(day_t, b.t.values[i], side='right') - 2
        s = 1 if (C[i] > hh[i] and k >= 50 and up_d[k]) else -1 if (C[i] < ll[i] and k >= 50 and dn_d[k]) else 0
        if not s:
            i += 1; continue
        L = hh[i] if s == 1 else ll[i]
        j, got = i + 1, None
        while j < min(len(b), i + wait):
            if s * (C[j] - (L - s * a[j])) < 0:
                break                                           # closed well back through: failed break
            touched = (Ll[j] <= L + tol * a[j]) if s == 1 else (Hh[j] >= L - tol * a[j])
            if touched and s * (C[j] - L) > 0:
                got = j; break
            j += 1
        if got is not None:
            sig.append((b['last'].values[got] + 3600, s, C[got], L - s * a[got], a[got]))
            i = got + 1
        else:
            i = j + 1
    return sig

if __name__ == '__main__':
    res = []
    for shift in (0, 2):                                     # MT5 candles (00 UTC) and TradingView's (22/02 UTC)
        b4 = bars(14400, shift); d1 = bars(86400, shift)
        for n in (20, 40, 60):
            for tk in (2.0, 3.0, 4.0):
                tr = run(donchian(b4, n), tk)
                res.append({'sys': f'donchian{n}', 'exit': f'trail{tk}ATR', 'shift': shift, **summary(tr)})
        for tk, tp, part in ((3.0, None, None), (0, 1.0, None), (0, 1.5, None), (3.0, None, 0.5), (2.0, None, 0.5)):
            tr = run(ema_pullback(b4, d1), tk, tp, part)
            res.append({'sys': 'ema_pullback', 'exit': f'trail{tk} tp{tp} part{part}', 'shift': shift, **summary(tr)})
            tr = run(break_retest(b4, d1), tk, tp, part)
            res.append({'sys': 'break_retest', 'exit': f'trail{tk} tp{tp} part{part}', 'shift': shift, **summary(tr)})
    R = pd.DataFrame(res)
    pd.set_option('display.width', 250)
    print(R.to_string())
    R.to_csv('trend_grid.csv', index=False)
