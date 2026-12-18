"""Scalping Bot (backend/scalper rules) on Deriv synthetic indices, tick by tick, Jan 1 - Dec 18 2026.

Runs on the server where the MT5 tick history is (ticks from research/scripts/ticks.py, real bid/ask):
    python scalp_ticks_run.py "Volatility 90 (1s) Index" ...     -> /opt/algoedge/research_out/scalp_syn/<symbol>.json

Same rules as backend/scalper/sim.py: a stop grid on both sides (levels, step, first level 1.2 steps away), every fill
with its stop (initial stop = trailing distance), trailing stop, the side that was taken out re-laid at the new price
("reopen") or both sides moved ("both"), 20% daily loss limit (open losses included), blown = equity at zero; with
"reset 24h" a side that has nothing open and an unfilled grid is laid again at the new price once a day (without it
the grid can sit unfilled for weeks on a 24/7 index). Distances in multiples of A1 = the median 1-minute range.
Settings search at $1,000 and the minimum lot; then the best setting and the default (1 x A1, stop 4 steps, 20 levels,
reopen) on $200/$500/$700/$1,000 at four risk levels, a blown account replaced by a fresh one of the same size."""
import os, sys, json, math, time, glob
import numpy as np, pandas as pd
from numba import njit

STORE = os.getenv('TICK_STORE', '/opt/algoedge/ticks') + '/Deriv.com'
OUT = '/opt/algoedge/research_out/scalp_syn'
os.makedirs(OUT, exist_ok=True)
SPECS = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'scalp_specs.json')))
T0 = pd.Timestamp('2026-01-01', tz='UTC').timestamp(); T1 = pd.Timestamp('2026-12-19', tz='UTC').timestamp()
SPLIT = pd.Timestamp('2026-07-01', tz='UTC').timestamp()

def safe(s):
    import re
    return re.sub(r'[^A-Za-z0-9_.-]+', '_', s.replace(' ', '_')).strip('_')

def load_ticks(sym):
    norm = lambda x: ''.join(ch for ch in x.lower() if ch.isalnum())
    cand = [p for p in glob.glob(os.path.join(STORE, '*')) if norm(os.path.basename(p)) == norm(sym)]
    if not cand: raise RuntimeError('no ticks stored for ' + sym)
    d = cand[0]
    fs = sorted(glob.glob(os.path.join(d, '*.npz')))
    ts, bs, as_ = [], [], []
    for f in fs:
        z = np.load(f); t = z['t'].astype(np.float64)
        if len(t) == 0: continue
        if t[0] > 1e11: t = t / 1000.0
        ts.append(t); bs.append(z['bid'].astype(np.float64)); as_.append(z['ask'].astype(np.float64))
    t = np.concatenate(ts); b = np.concatenate(bs); a = np.concatenate(as_)
    o = np.argsort(t, kind='stable'); t, b, a = t[o], b[o], a[o]
    m = (t >= T0) & (t < T1) & (b > 0) & (a >= b)
    return t[m], b[m], a[m]

@njit(cache=True)
def decimate(t, b, a, thr):
    n = len(t); keep = np.zeros(n, np.bool_); keep[0] = True; keep[n - 1] = True
    lm = (a[0] + b[0]) / 2; ls = a[0] - b[0]
    for i in range(1, n):
        m = (a[i] + b[i]) / 2; s = a[i] - b[i]
        if abs(m - lm) >= thr or abs(s - ls) >= thr:
            keep[i] = True; lm = m; ls = s
    return keep

def a1_of(t, b, a):
    mid = (a + b) / 2
    k = (t // 60).astype(np.int64)
    s = pd.DataFrame({'k': k, 'm': mid}).groupby('k').m.agg(['max', 'min'])
    return float(np.median(s['max'] - s['min']))

@njit(cache=True)
def sim(pt, bid, ask, levels, step, off, isl, trd, trs, tst, both, lim, pv, bal0, i0, i1=-1, reset_s=0.0):
    """Returns (trades array [t_out, pnl, side], n_trades, blown_index (-1), max_dd, max_open, end_balance)."""
    cap = 1500000
    tr = np.empty((cap, 3), np.float64); ntr = 0
    ordp = np.zeros((2, levels)); onx = np.zeros(2, np.int64); olen = np.zeros(2, np.int64)
    laid = np.zeros(2, np.int64); used = np.zeros(2, np.bool_)
    P = 4 * levels + 4
    ps = np.zeros(P, np.int64); pe = np.zeros(P); pst = np.zeros(P); np_ = 0
    bal = bal0; peak = bal; mdd = 0.0; mopen = 0
    day = -1; day_start = bal; day_pnl = 0.0; halted = -1
    blown = -1
    rper = -1
    iend = len(pt) if i1 < 0 else i1
    for i in range(i0, iend):
        tt = pt[i]; b = bid[i]; a = ask[i]
        d = int(tt // 86400)
        if d != day:
            day = d; day_start = bal; day_pnl = 0.0
        if reset_s > 0:
            rp = int(tt // reset_s)
            if rp != rper:
                rper = rp
                for s in range(2):                    # unfilled grid on a side with nothing open: lay it again here
                    nopen = 0
                    for k in range(np_):
                        if ps[k] == s: nopen += 1
                    if nopen == 0:
                        olen[s] = 0; onx[s] = 0; laid[s] = 0; used[s] = False
        # fills
        while onx[0] < olen[0] and a >= ordp[0, onx[0]]:
            e = max(ordp[0, onx[0]], a); onx[0] += 1
            if np_ < P:
                ps[np_] = 0; pe[np_] = e; pst[np_] = e - isl; np_ += 1
        while onx[1] < olen[1] and b <= ordp[1, onx[1]]:
            e = min(ordp[1, onx[1]], b); onx[1] += 1
            if np_ < P:
                ps[np_] = 1; pe[np_] = e; pst[np_] = e + isl; np_ += 1
        if np_ > mopen: mopen = np_
        # stops
        k = 0
        while k < np_:
            hit = False; ex = 0.0
            if ps[k] == 0 and b <= pst[k]:
                hit = True; ex = min(pst[k], b)
            elif ps[k] == 1 and a >= pst[k]:
                hit = True; ex = max(pst[k], a)
            if hit:
                pnl = ((ex - pe[k]) if ps[k] == 0 else (pe[k] - ex)) * pv
                bal += pnl; day_pnl += pnl
                if ntr < cap:
                    tr[ntr, 0] = tt; tr[ntr, 1] = pnl; tr[ntr, 2] = ps[k]; ntr += 1
                np_ -= 1
                ps[k] = ps[np_]; pe[k] = pe[np_]; pst[k] = pst[np_]
            else:
                k += 1
        # equity
        flo = 0.0
        for k in range(np_):
            flo += ((b - pe[k]) if ps[k] == 0 else (pe[k] - a)) * pv
        eq = bal + flo
        if eq > peak:
            peak = eq
        elif peak - eq > mdd:
            mdd = peak - eq
        if eq <= 0:
            for k in range(np_):
                ex = b if ps[k] == 0 else a
                pnl = ((ex - pe[k]) if ps[k] == 0 else (pe[k] - ex)) * pv
                bal += pnl
                if ntr < cap:
                    tr[ntr, 0] = tt; tr[ntr, 1] = pnl; tr[ntr, 2] = ps[k]; ntr += 1
            np_ = 0
            blown = i
            break
        if halted == d:
            continue
        if lim > 0 and day_start > 0 and day_pnl + flo <= -lim * day_start:
            for k in range(np_):
                ex = b if ps[k] == 0 else a
                pnl = ((ex - pe[k]) if ps[k] == 0 else (pe[k] - ex)) * pv
                bal += pnl; day_pnl += pnl
                if ntr < cap:
                    tr[ntr, 0] = tt; tr[ntr, 1] = pnl; tr[ntr, 2] = ps[k]; ntr += 1
            np_ = 0
            olen[0] = 0; olen[1] = 0; onx[0] = 0; onx[1] = 0; laid[0] = 0; laid[1] = 0; used[0] = False; used[1] = False
            halted = d
            continue
        # lay / re-lay (24/7 session)
        for s in range(2):
            if laid[s] > 0 and onx[s] > 0:
                used[s] = True
        mid = (a + b) / 2
        done0 = False; done1 = False
        for s in range(2):
            if (s == 0 and done0) or (s == 1 and done1):
                continue
            nopen = 0
            for k in range(np_):
                if ps[k] == s: nopen += 1
            if nopen > 0 or (olen[s] - onx[s] > 0 and not used[s]):
                continue
            for x in range(2):
                if x != s:
                    if not both: continue
                    oo = 0
                    for k in range(np_):
                        if ps[k] == x: oo += 1
                    if oo > 0: continue
                for q in range(levels):
                    ordp[x, q] = (mid + off + q * step) if x == 0 else (mid - off - q * step)
                olen[x] = levels; onx[x] = 0; laid[x] = levels; used[x] = False
                if x == 0: done0 = True
                else: done1 = True
        # trail
        for k in range(np_):
            if ps[k] == 0:
                if b - pe[k] >= trs:
                    ns = b - trd
                    if ns >= pst[k] + tst: pst[k] = ns
            else:
                if pe[k] - a >= trs:
                    ns = a + trd
                    if ns <= pst[k] - tst: pst[k] = ns
    if blown < 0 and np_ > 0:
        b = bid[iend - 1]; a = ask[iend - 1]
        for k in range(np_):
            ex = b if ps[k] == 0 else a
            pnl = ((ex - pe[k]) if ps[k] == 0 else (pe[k] - ex)) * pv
            bal += pnl
            if ntr < cap:
                tr[ntr, 0] = pt[iend - 1]; tr[ntr, 1] = pnl; tr[ntr, 2] = ps[k]; ntr += 1
    return tr[:ntr].copy(), blown, mdd, mopen, bal


def run(T, B, A, A1, k, m, lv, both, reset_h, lot, pv1, bal0, refill=True):
    step = k * A1; pv = lot * pv1
    i0 = 0; parts = []; blows = []; mdd = 0.0; mo = 0
    while i0 < len(T):
        tr, blown, dd, mopen, bal = sim(T, B, A, lv, step, 1.2 * step, m * step, m * step, 0.0, step / 10, both, 0.20, pv, bal0, i0, -1,
                                        float(reset_h) * 3600.0)
        parts.append(tr); mdd = max(mdd, dd); mo = max(mo, mopen)
        if blown < 0: break
        blows.append(float(T[blown]))
        if not refill: break
        i0 = blown + 1
    tr = np.concatenate(parts) if parts else np.zeros((0, 3))
    return tr, blows, mdd, mo

def series(tr, blows, bal0):
    idx = pd.date_range(pd.Timestamp(T0, unit='s'), pd.Timestamp(T1 - 1, unit='s'), freq='D')
    s = pd.Series(tr[:, 1], index=pd.to_datetime(tr[:, 0], unit='s')) if len(tr) else pd.Series(dtype=float)
    day = s.groupby(s.index.normalize()).sum().reindex(idx, fill_value=0.0) if len(s) else pd.Series(0.0, index=idx)
    wk = day.groupby(pd.Grouper(freq='W-SUN')).sum(); mo = day.groupby(pd.Grouper(freq='MS')).sum()
    return day, wk, mo

def summary(tr, blows, mdd, mo_open, bal0, lot, full=False):
    day, wk, mo = series(tr, blows, bal0)
    n = len(tr); p = tr[:, 1] if n else np.zeros(0)
    gp, gl = p[p > 0].sum(), -p[p < 0].sum()
    r = dict(lot=round(lot, 3), n=int(n), win=round(float((p > 0).mean() * 100), 1) if n else 0.0, net=round(float(p.sum()), 2),
             blown=len(blows), first_blow=str(pd.Timestamp(blows[0], unit='s').date()) if blows else None,
             dd=round(float(mdd), 2), pf=round(float(gp / gl), 2) if gl > 0 else None, max_open=int(mo_open),
             wd=round(float(day.min()), 2), wd_d=str(day.idxmin().date()), bd=round(float(day.max()), 2),
             ww=round(float(wk.min()), 2), ww_d=str(wk.idxmin().date()), wm=round(float(mo.min()), 2), wm_d=mo.idxmin().strftime('%Y-%m'),
             ld=int((day < 0).sum()), lw=int((wk < 0).sum()), lm=int((mo < 0).sum()), nd=int(len(day)), nw=int(len(wk)), nm=int(len(mo)),
             h1=round(float(p[tr[:, 0] < SPLIT].sum()), 2) if n else 0.0, h2=round(float(p[tr[:, 0] >= SPLIT].sum()), 2) if n else 0.0)
    if full:
        r['wk'] = [round(float(x), 1) for x in wk.values]; r['mo'] = [round(float(x), 1) for x in mo.values]
        # account balance at each week end (a blown account restarts at bal0)
        eq = bal0; bl = sorted(blows); bi = 0; curve = []
        for d, v in day.items():
            eq += v
            while bi < len(bl) and pd.Timestamp(bl[bi], unit='s').normalize() <= d:
                eq = bal0; bi += 1
            if d.dayofweek == 6: curve.append(round(eq, 1))
        r['eqw'] = curve
    return r

KS = [0.5, 1.0, 2.0, 4.0]; MS = [2, 4, 8]; LVS = [5, 20]; BOTHS = [False, True]; RESETS = [0, 24]
BALS = [200, 500, 700, 1000]; RISKS = {'low': 0.05, 'medium': 0.15, 'high': 0.40, 'very high': 1.00}

def main(sym):
    t0 = time.time()
    pv1, vmin, vstep = SPECS[sym]
    T, B, A = load_ticks(sym)
    raw = len(T); A1 = a1_of(T, B, A); spr = float(np.median(A - B))
    keep = decimate(T, B, A, 0.5 * A1 / 8)
    T, B, A = T[keep], B[keep], A[keep]
    s1 = []
    for k in KS:
        for m in MS:
            for lv in LVS:
                for both in BOTHS:
                    for rs in RESETS:
                        tr, bl, dd, mo = run(T, B, A, A1, k, m, lv, both, rs, vmin, pv1, 1000.0)
                        p = tr[:, 1] if len(tr) else np.zeros(0)
                        s1.append([k, m, lv, int(both), rs, int(len(tr)), round(float(p.sum()), 2), round(float(p[tr[:, 0] < SPLIT].sum()), 2) if len(tr) else 0.0,
                                   round(float(p[tr[:, 0] >= SPLIT].sum()), 2) if len(tr) else 0.0, len(bl), round(float(dd), 2),
                                   round(float((p > 0).mean() * 100), 1) if len(tr) else 0.0])
    df = pd.DataFrame(s1, columns=['k', 'm', 'lv', 'both', 'rs', 'n', 'net', 'h1', 'h2', 'blown', 'dd', 'win'])
    ok = df[(df.h1 > 0) & (df.h2 > 0) & (df.blown == 0) & (df.n >= 100)].copy()
    if len(ok):
        ok['sc'] = ok.net / ok.dd.clip(lower=1e-9); best = ok.sort_values('sc', ascending=False).iloc[0]
    else:
        df['sc'] = df.net / df.dd.clip(lower=1e-9); best = df.sort_values('net', ascending=False).iloc[0]
    sets = {'best': (best.k, int(best.m), int(best.lv), bool(best.both), int(best.rs)), 'default': (1.0, 4, 20, False, 0)}
    res = dict(sym=sym, A1=A1, spread=spr, ticks=raw, kept=int(len(T)), pv1=pv1, vmin=vmin, vstep=vstep, best_ok=bool(len(ok)),
               s1=s1, sets={k: list(v) for k, v in sets.items()}, runs={})
    for sn, (k, m, lv, both, rs) in sets.items():
        grid_risk_per_lot = lv * m * k * A1 * pv1
        for bal in BALS:
            for rn, rf in RISKS.items():
                lot = max(vmin, math.floor(rf * bal / grid_risk_per_lot / vstep + 1e-9) * vstep)
                tr, bl, dd, mo = run(T, B, A, A1, k, m, lv, both, rs, lot, pv1, float(bal))
                full = (rn == 'medium') or (rn == 'low' and sn == 'best')
                res['runs'][f'{sn}|{bal}|{rn}'] = summary(tr, bl, dd, mo, float(bal), lot, full)
    res['secs'] = round(time.time() - t0)
    json.dump(res, open(os.path.join(OUT, safe(sym) + '.json'), 'w'))
    print('DONE', sym, res['secs'], 's', raw, 'ticks', flush=True)

if __name__ == '__main__':
    for s in sys.argv[1:]:
        try:
            main(s)
        except Exception as e:
            print('ERR', s, repr(e), flush=True)
