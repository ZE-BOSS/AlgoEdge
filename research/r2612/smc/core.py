"""Market-structure primitives for the SMC zoning study (no indicators).

Everything is computed from OHLC only:
  swings     fractal pivots, confirmed `n` bars after the pivot (no look-ahead)
  structure  BOS / CHoCH on a close beyond the last confirmed swing
  OB         the last opposite candle at the base of the leg that broke structure
  FVG        three-candle imbalance inside that leg
"""
import os
import numpy as np
import pandas as pd

DATA = os.path.join(os.path.dirname(__file__), '..', '..', '..', 'data', 'deriv_new')

# round-trip cost in price units, broker minimum lot, lot step (MT5 measured, see backend/wickwall/playbook.py)
SPECS = {
    'Volatility 100 (1s) Index': (0.455, 1.0, 0.01),
    'Volatility 100 Index': (0.299, 1.0, 0.01),
    'Volatility 90 (1s) Index': (4.1873, 0.1, 0.01),
    'Volatility 90 Index': (61.6798, 0.05, 0.01),
    'Volatility 75 (1s) Index': (1.378, 0.05, 0.001),
    'Volatility 75 Index': (14.638, 0.01, 0.001),
}
SYMS = ['Volatility 100 (1s) Index', 'Volatility 100 Index', 'Volatility 90 (1s) Index', 'Volatility 90 Index']


def load_m5(sym, extra=None):
    f = os.path.join(DATA, sym.replace(' ', '_') + '_M5.npz')
    z = np.load(f)
    df = pd.DataFrame({k: z[k] for k in ('time', 'open', 'high', 'low', 'close')})
    if extra is not None and os.path.exists(extra):
        x = pd.read_parquet(extra)
        df = pd.concat([df, x[~x.time.isin(df.time)]]).sort_values('time')
    return df.reset_index(drop=True)


def resample(df, sec):
    g = (df.time // sec) * sec
    out = df.groupby(g).agg(open=('open', 'first'), high=('high', 'max'), low=('low', 'min'), close=('close', 'last'))
    out.index.name = 'time'
    return out.reset_index()


def pivots(h, l, n):
    """ph[j], pl[j] True when bar j is a swing high/low with n bars each side.
    Usable only from bar j+n (confirmation)."""
    N = len(h)
    ph = np.zeros(N, bool); pl = np.zeros(N, bool)
    for j in range(n, N - n):
        hh = h[j]
        if hh > h[j - n:j].max() and hh >= h[j + 1:j + n + 1].max():
            ph[j] = True
        ll = l[j]
        if ll < l[j - n:j].min() and ll <= l[j + 1:j + n + 1].min():
            pl[j] = True
    return ph, pl


def ob_of_leg(o, h, l, c, a, b, d):
    """Order block for a leg that broke structure in direction d between bars a..b (inclusive).
    Bullish: the base of the leg is the lowest low in [a, b]; the OB is the last bearish candle at or
    before that base (inside the leg), or the base candle itself. Returns (lo, hi, ob_idx, base_idx)."""
    seg = slice(a, b + 1)
    if d > 0:
        k = a + int(np.argmin(l[seg]))
        j = k
        while j >= a and not (c[j] < o[j]):
            j -= 1
        if j < a or k - j > 3:
            j = k
        return min(l[j], l[k]), h[j], j, k
    k = a + int(np.argmax(h[seg]))
    j = k
    while j >= a and not (c[j] > o[j]):
        j -= 1
    if j < a or k - j > 3:
        j = k
    return l[j], max(h[j], h[k]), j, k


def fvgs(h, l, a, b, d):
    """Fair-value gaps between bars a..b in direction d: list of (lo, hi, mid_idx)."""
    out = []
    for j in range(a + 1, b):
        if d > 0 and l[j + 1] > h[j - 1]:
            out.append((h[j - 1], l[j + 1], j))
        if d < 0 and h[j + 1] < l[j - 1]:
            out.append((h[j + 1], l[j - 1], j))
    return out


def structure(df, n):
    """Run the swing structure state machine. Returns a list of break events.
    Each event: i (bar that closed beyond the swing), d (+1 up / -1 down), kind ('BOS'|'CHOCH'),
    level, swing (index of the broken swing), base (index of the leg base), ob (lo, hi), ob_i,
    fvg (list), t_close (unix time when bar i closed)."""
    o = df.open.values; h = df.high.values; l = df.low.values; c = df.close.values; t = df.time.values
    step = int(np.median(np.diff(t)))
    ph, pl = pivots(h, l, n)
    top = None; bot = None      # (price, idx) of last confirmed swing high / low
    top_x = bot_x = True        # already broken
    trend = 0
    ev = []
    for i in range(len(c)):
        j = i - n
        if j >= 0:
            if ph[j]:
                top = (h[j], j); top_x = False
            if pl[j]:
                bot = (l[j], j); bot_x = False
        if top is not None and not top_x and c[i] > top[0]:
            kind = 'BOS' if trend == 1 else 'CHOCH'
            lo, hi, obi, k = ob_of_leg(o, h, l, c, top[1], i, 1)
            ev.append(dict(i=i, d=1, kind=kind, level=top[0], swing=top[1], base=k, ob=(lo, hi), ob_i=obi,
                           fvg=fvgs(h, l, k, i, 1), t_close=int(t[i]) + step))
            trend = 1; top_x = True
        if bot is not None and not bot_x and c[i] < bot[0]:
            kind = 'BOS' if trend == -1 else 'CHOCH'
            lo, hi, obi, k = ob_of_leg(o, h, l, c, bot[1], i, -1)
            ev.append(dict(i=i, d=-1, kind=kind, level=bot[0], swing=bot[1], base=k, ob=(lo, hi), ob_i=obi,
                           fvg=fvgs(h, l, k, i, -1), t_close=int(t[i]) + step))
            trend = -1; bot_x = True
    return ev, ph, pl


def summarize(trades, sym, risk_usd=10.0, bal0=1000.0):
    """trades: list of dicts with t_in, t_out, r (net R), risk (price), d. Returns stats dict."""
    cost, vmin, _ = SPECS[sym]
    if not trades:
        return dict(sym=sym, n=0)
    df = pd.DataFrame(trades).sort_values('t_out')
    r = df.r.values
    eq = np.cumsum(r)
    dd = (np.maximum.accumulate(np.concatenate([[0], eq])) - np.concatenate([[0], eq])).max()
    streak = best = 0
    for x in r:
        streak = streak + 1 if x < 0 else 0
        best = max(best, streak)
    days = pd.to_datetime(df.t_out, unit='s').dt.floor('D')
    dayr = df.groupby(days).r.sum()
    mon = df.groupby(pd.to_datetime(df.t_out, unit='s').dt.strftime('%Y-%m')).r.sum()
    # smallest stop in the sample decides whether $risk_usd can be met at the broker minimum lot
    min_risk_usd = (df.risk.values * vmin).max()
    weeks = max(1.0, (df.t_out.max() - df.t_in.min()) / 604800)
    return dict(sym=sym, n=len(r), per_wk=round(len(r) / weeks, 2), win=round((r > 0).mean() * 100, 1),
                R=round(r.sum(), 1), avgR=round(r.mean(), 3), ddR=round(dd, 1), streak=best,
                pf=round(r[r > 0].sum() / max(1e-9, -r[r < 0].sum()), 2),
                usd=round(r.sum() * risk_usd, 0), dd_usd=round(dd * risk_usd, 0),
                loss_days=round((dayr < 0).mean() * 100, 1), green_months=f"{(mon > 0).sum()}/{len(mon)}",
                months=' '.join(f"{v:+.1f}" for v in mon.values), worst_trade_usd_at_min_lot=round(min_risk_usd, 1))
