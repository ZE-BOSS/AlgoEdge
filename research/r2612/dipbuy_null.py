"""QL_DipBuy (the live V90 (1s) strategy) on every Deriv volatility index, real data vs random walks.
Sessions = 09:30-16:00 New York windows (as the live strategy builds them, weekends included on synthetics).
Buy the session close on IBS<0.2 / cumulative RSI(2)<35 / 3 lower closes, above SMA(n) of session closes; exit at
the first later close above SMA5, after 10 sessions, or at the 10% disaster stop. P&L in % of price at 1x notional,
after the spread and the -9%/yr long swap."""
import sys, os, json, numpy as np, pandas as pd
from types import SimpleNamespace
from common import ROOT, load_m5, cost_for
sys.path.insert(0, ROOT)
from backend.strategies.strategy_roboquant.engine_quant import dipbuy_signals
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'out')

def sessions(t, h, l, c):
    ts = pd.to_datetime(t, unit='s', utc=True).tz_convert('America/New_York')
    hm = ts.hour * 100 + ts.minute; d = ts.date
    df = pd.DataFrame({'d': d, 'hm': hm, 'h': h, 'l': l, 'c': c})
    s = df[(df.hm >= 930) & (df.hm < 1600)].groupby('d').agg(h=('h', 'max'), l=('l', 'min'), c=('c', 'last'), n=('c', 'size'))
    s = s[s.n >= 70]
    # lowest low between consecutive session closes (for the disaster stop)
    df['k'] = np.searchsorted(np.array([pd.Timestamp(x).toordinal() for x in s.index]), np.array([x.toordinal() for x in d]), side='left')
    return s

def run_dip(t, h, l, c, cost_pct, sma_days=200, swap_yr=0.09):
    s = sessions(t, h, l, c)
    H, L, C = s.h.values, s.l.values, s.c.values
    p = SimpleNamespace(sma_days=sma_days, ibs_below=0.2, use_cum_rsi=True, cum_rsi_below=35.0, use_down_days=True, down_days=3)
    sig = dipbuy_signals(H, L, C, p)
    out = []; i = 0
    while i < len(C):
        if not sig[i]: i += 1; continue
        e = C[i]; stop = e * 0.9; x = None
        for j in range(i + 1, min(len(C), i + 11)):
            if L[j] <= stop: x = (j, stop); break
            if C[j] > C[j - 4:j + 1].mean(): x = (j, C[j]); break
        if x is None:
            j = min(len(C) - 1, i + 10)
            if j == i: break
            x = (j, C[j])
        j, px = x
        days = j - i
        out.append(100 * (px / e - 1) - cost_pct - 100 * swap_yr * days / 365)
        i = j + 1
    return np.array(out)

def summ(r):
    if len(r) == 0: return dict(n=0)
    eq = np.cumsum(r); dd = float((np.maximum.accumulate(np.r_[0, eq])[1:] - eq).max())
    return dict(n=int(len(r)), win=round(float((r > 0).mean()), 3), avg_pct=round(float(r.mean()), 3), tot_pct=round(float(r.sum()), 2),
                dd_pct=round(dd, 2), pf=round(float(r[r > 0].sum() / max(1e-9, -r[r < 0].sum())), 2), worst=round(float(r.min()), 2))

def rw_m5(t, c, seed, sub=30, years=None):
    rng = np.random.default_rng(seed); lr = np.diff(np.log(c)); sig = np.std(lr)
    n = len(c) if years is None else int(years * 365 * 288)
    tt = t if years is None else (t[0] + 300 * np.arange(n))
    st = rng.standard_normal((n, sub)).astype(np.float32) * (sig / np.sqrt(sub)) - np.float32(sig * sig / 2 / sub)  # price martingale (fair index)
    path = np.cumsum(st, axis=1); base = np.r_[0, np.cumsum(path[:-1, -1])]
    lp = np.log(c[0]) + base[:, None] + path
    return tt, np.exp(lp.max(1)), np.exp(lp.min(1)), np.exp(lp[:, -1])

if __name__ == '__main__':
    syms = sys.argv[1:]; res = {}
    for sym in syms:
        df, pt = load_m5(sym); t, h, l, c = df.t.values, df.h.values, df.l.values, df.c.values
        cost_pct = 100 * cost_for(sym, df, pt) / float(np.median(c))
        r = {'cost_pct': cost_pct}
        for n in (200, 50):
            real = run_dip(t, h, l, c, cost_pct, n)
            nulls = [summ(run_dip(*rw_m5(t, c, 500 + k), cost_pct, n)) for k in range(100)]
            tot = np.array([x.get('tot_pct', 0) for x in nulls]); win = np.array([x.get('win', 0) for x in nulls if x.get('n')])
            r[f'sma{n}'] = dict(real=summ(real), null_tot_pct_q=[round(float(q), 2) for q in np.percentile(tot, [5, 25, 50, 75, 95])],
                                null_win_med=round(float(np.median(win)), 3), real_tot_pctile=round(float((tot < summ(real).get('tot_pct', 0)).mean()), 2))
        # long run on a 5-year random walk: the strategy's true long-run figures when there is nothing to find
        lng = [summ(run_dip(*rw_m5(t, c, 900 + k, years=5), cost_pct, 200)) for k in range(20)]
        r['rw_5yr'] = dict(avg_pct_med=float(np.median([x['avg_pct'] for x in lng])), win_med=float(np.median([x['win'] for x in lng])),
                           dd_med=float(np.median([x['dd_pct'] for x in lng])), worst_med=float(np.median([x['worst'] for x in lng])),
                           tot_q=[round(float(q), 1) for q in np.percentile([x['tot_pct'] for x in lng], [10, 50, 90])])
        res[sym] = r; print(sym, json.dumps(r), flush=True)
        json.dump(res, open(os.path.join(OUT, f'dipbuy_{syms[0]}.json'), 'w'), indent=1)
