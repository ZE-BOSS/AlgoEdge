"""Do Deriv volatility indices have memory that a zone / dip strategy can use?  Real data vs random walks.
1. Statistical checks on real M5: autocorrelation of returns, variance ratio at 1h / 4h / 1 day.
2. 'Zone respect': when price returns to a 4H first-reaction zone, how often does it turn 1 ATR before breaking
   1 ATR through?  Real vs simulated random walks with the same volatility (Deriv describes these indices as
   generated with constant volatility; if the real figure sits inside the random-walk range, the zones carry no
   information beyond what chance produces).
3. Strategy null: the WICKWALL-4H grid and the dip-buy run on 30 random-walk paths; where does the real result sit?"""
import sys, os, json, pickle, time, numpy as np, pandas as pd
from common import C, frames, cost_for, stats
from ww4h import zones_for, events_htf, run_trades, EXITS
from data import resample
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'out')

def rw_frames(df_real, seed, sub=60):
    """Random walk with the real series' 5m log-return volatility, same bar times; OHLC from `sub` sub-steps."""
    rng = np.random.default_rng(seed)
    c = df_real.c.values; lr = np.diff(np.log(c)); sig = np.std(lr)
    n = len(c); steps = rng.standard_normal((n, sub)).astype(np.float32) * (sig / np.sqrt(sub)) - np.float32(sig * sig / 2 / sub)  # price martingale (fair index)
    path = np.cumsum(steps, axis=1); base = np.r_[0, np.cumsum(path[:-1, -1])]
    lp = np.log(c[0]) + base[:, None] + path
    o = np.exp(np.r_[np.log(c[0]), lp[:-1, -1]]); h = np.exp(np.maximum(lp.max(1), np.log(o))); l = np.exp(np.minimum(lp.min(1), np.log(o))); cl = np.exp(lp[:, -1])
    df = pd.DataFrame({'t': df_real.t.values, 'o': o, 'h': h, 'l': l, 'c': cl})
    fr = {300: df}
    for g in (900, 3600, 14400, 86400): fr[g] = resample(df, g)
    return fr

def stat_checks(df):
    c = df.c.values; out = {}
    for g, name in ((1, '5m'), (12, '1h'), (48, '4h')):
        r = np.diff(np.log(c[::g]))
        out[f'ac1_{name}'] = round(float(np.corrcoef(r[:-1], r[1:])[0, 1]), 4)
    r1 = np.diff(np.log(c))
    for q, name in ((12, '1h'), (48, '4h'), (288, '1d')):
        rq = np.log(c[q:]) - np.log(c[:-q])
        out[f'VR_{name}'] = round(float(np.var(rq) / (q * np.var(r1))), 3)
    out['ann_vol'] = round(float(np.std(r1) * np.sqrt(288 * 365)), 3)
    return out

def zone_respect(fr, k_rev=1.0):
    zs = C.piv_zones(fr[14400], 14400, 'piv4', 2, 2, 2.5, 12, 45 * 86400)
    df = fr[3600]; h, l, c, t = df.h.values, df.l.values, df.c.values, df.t.values; A4 = C.atr(fr[14400]); t4 = fr[14400].t.values
    res = []
    for z in zs:
        i0 = np.searchsorted(t, z.born)
        if i0 >= len(t): continue
        a = A4[min(len(A4) - 1, max(0, np.searchsorted(t4, z.born) - 1))]
        s = -1 if z.side == 'S' else 1
        # first touch from the right side
        tt = None
        for i in range(i0, min(len(t), i0 + 45 * 24)):
            if (s == -1 and h[i] >= z.bot) or (s == 1 and l[i] <= z.top): tt = i; break
        if tt is None: continue
        edge = z.top if s == -1 else z.bot
        out = None
        for i in range(tt, min(len(t), tt + 24 * 10)):
            if s == -1:
                if h[i] >= edge + k_rev * a: out = 0; break
                if l[i] <= z.bot - k_rev * a: out = 1; break
            else:
                if l[i] <= edge - k_rev * a: out = 0; break
                if h[i] >= z.top + k_rev * a: out = 1; break
        if out is not None: res.append(out)
    return (float(np.mean(res)) if res else np.nan), len(res)

def ww4h_grid(fr, cost):
    out = {}
    for zn, zm in {'Z1': ('pdw', 'clu4'), 'Z2': ('piv4', 'pivD'), 'Z3': ('pdw', 'clu4', 'piv4', 'pivD')}.items():
        ev = events_htf(fr, zones_for(fr, zm), 14400)
        for trd in (False, True):
            for xn, ex in EXITS.items():
                tr = run_trades(fr, ev, cost, ex, trend=trd)
                out[(zn, trd, xn[:2])] = float(np.sum([x['R'] for x in tr])) if tr else 0.0
    return out

if __name__ == '__main__':
    sym = sys.argv[1]; N = int(sys.argv[2]) if len(sys.argv) > 2 else 30
    fr, df, pt = frames(sym); cost = cost_for(sym, df, pt)
    t0 = time.time()
    res = dict(sym=sym, checks=stat_checks(fr[300]), cost=cost)
    res['real_zone'] = zone_respect(fr)
    res['real_grid'] = {'|'.join(map(str, k)): v for k, v in ww4h_grid(fr, cost).items()}
    nz, ng, nchk = [], [], []
    for sd in range(N):
        f2 = rw_frames(fr[300], 1000 + sd)
        nchk.append(stat_checks(f2[300])); nz.append(zone_respect(f2)[0])
        ng.append({'|'.join(map(str, k)): v for k, v in ww4h_grid(f2, cost).items()})
        print(sym, sd, round(time.time() - t0), flush=True)
    res['null_zone'] = nz; res['null_grid'] = ng; res['null_checks'] = nchk
    json.dump(res, open(os.path.join(OUT, f'null_{sym}.json'), 'w'))
