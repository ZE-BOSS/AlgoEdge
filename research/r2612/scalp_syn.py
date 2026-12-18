"""Scalping Bot (backend/scalper) on the Deriv synthetic indices - Volatility, Crash, Boom, Step, Jump.

Same rules as backend/scalper/sim.py (stop grid both sides, every fill with its stop, trailing stop, the side that was
taken out re-laid at the new price, 20% daily loss limit, blown = equity at zero), compiled with numba so thousands of
runs fit. Prices: Deriv MT5 5-minute bars, Jan 1 - Oct 1 2026 (all the history cached for these symbols). Inside each
bar the price walks open -> the nearer extreme -> the other extreme -> close in steps of a quarter of the grid step,
so every level on the way fills at its own price; spread = 1.3 x the median bar spread, half on each side.
Distances are in multiples of A5 = the symbol's median 5-minute range."""
import os, sys, json, math, time, numpy as np, pandas as pd
from numba import njit

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SYN = os.path.join(ROOT, 'data/deriv_new')
SPECS = json.load(open(os.path.join(SYN, 'specs.json')))
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'out', 'scalp')
os.makedirs(OUT, exist_ok=True)

def symbols():
    out = []
    for f in sorted(os.listdir(SYN)):
        if not f.endswith('_M5.npz'): continue
        s = f[:-7]
        if (s.startswith('Volatility_') and '250' not in s) or s.startswith('Crash_') and 'Boom' not in s or s.startswith('Boom_') \
                or s.startswith('Step_Index') or s.startswith('Multi_Step') or s.startswith('Jump_'):
            out.append(s)
    return out

def load(sym):
    d = np.load(os.path.join(SYN, sym + '_M5.npz'))
    sp = SPECS[sym.replace('_', ' ')]
    t = d['time'].astype(np.int64); o, h, l, c = d['open'], d['high'], d['low'], d['close']
    pt = float(sp['point']); spr = 1.3 * float(np.median(d['spread_points'])) * pt
    pv1 = float(sp['trade_tick_value']) / float(sp['trade_tick_size'])     # $ per 1.0 move per 1 lot
    A5 = float(np.median(h - l))
    return dict(t=t, o=o, h=h, l=l, c=c, spr=spr, pv1=pv1, A5=A5, vmin=float(sp['volume_min']), vstep=float(sp['volume_step']),
                sym=sym)

@njit(cache=True)
def build_path(t, o, h, l, c, res):
    n = len(t)
    # count
    tot = 0
    prev = o[0]
    for i in range(n):
        if h[i] - o[i] < o[i] - l[i]:
            x1, x2 = h[i], l[i]
        else:
            x1, x2 = l[i], h[i]
        for a, b in ((prev, o[i]), (o[i], x1), (x1, x2), (x2, c[i])):
            tot += max(1, int(math.ceil(abs(b - a) / res)))
        prev = c[i]
    pt = np.empty(tot, np.float64); px = np.empty(tot, np.float64)
    k = 0
    prev = o[0]
    for i in range(n):
        if h[i] - o[i] < o[i] - l[i]:
            x1, x2 = h[i], l[i]
        else:
            x1, x2 = l[i], h[i]
        legs = ((prev, o[i]), (o[i], x1), (x1, x2), (x2, c[i]))
        cnt = 0
        for a, b in legs:
            cnt += max(1, int(math.ceil(abs(b - a) / res)))
        j = 0
        for a, b in legs:
            m = max(1, int(math.ceil(abs(b - a) / res)))
            for q in range(1, m + 1):
                px[k] = a + (b - a) * q / m
                pt[k] = t[i] + 299.0 * j / cnt
                k += 1; j += 1
        prev = c[i]
    return pt, px

@njit(cache=True)
def sim(pt, px, half, levels, step, off, isl, trd, trs, tst, both, lim, pv, bal0, i0, i1=-1, reset_s=0.0):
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
        tt = pt[i]; b = px[i] - half; a = px[i] + half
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
        mid = px[i]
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
        b = px[-1] - half; a = px[-1] + half
        for k in range(np_):
            ex = b if ps[k] == 0 else a
            pnl = ((ex - pe[k]) if ps[k] == 0 else (pe[k] - ex)) * pv
            bal += pnl
            if ntr < cap:
                tr[ntr, 0] = pt[-1]; tr[ntr, 1] = pnl; tr[ntr, 2] = ps[k]; ntr += 1
    return tr[:ntr].copy(), blown, mdd, mopen, bal

def run(D, path, k, m, levels, both, lot, bal0, refill=True, lim=0.20, reset_h=0):
    """One setting on one balance. With refill: a blown account is replaced by a fresh one of the same size."""
    pt, px = path
    step = k * D['A5']; off = 1.2 * step; isl = trd = m * step
    pv = lot * D['pv1']
    i0 = 0; trades = []; blows = []; dds = []; mopen = 0; ends = []
    while i0 < len(pt):
        tr, blown, mdd, mo, bal = sim(pt, px, D['spr'] / 2, levels, step, off, isl, trd, 0.0, step / 10, both, lim, pv, bal0, i0, -1, float(reset_h) * 3600.0)
        trades.append(tr); dds.append(mdd); mopen = max(mopen, mo); ends.append(bal)
        if blown < 0 or not refill:
            if blown >= 0: blows.append(pt[blown])
            break
        blows.append(pt[blown]); i0 = blown + 1
    T = np.concatenate(trades) if trades else np.zeros((0, 3))
    return dict(T=T, blows=blows, maxdd=max(dds) if dds else 0.0, max_open=mopen, lot=lot)

def summarize(res, bal0, t0, t1):
    T = res['T']; blows = res['blows']
    net = float(T[:, 1].sum()) if len(T) else 0.0
    deposits = bal0 * (1 + len(blows))
    out = dict(trades=int(len(T)), win=round(float((T[:, 1] > 0).mean() * 100), 1) if len(T) else 0.0, net=round(net, 2),
               blown=len(blows), first_blow=str(pd.to_datetime(blows[0], unit='s').date()) if blows else None,
               maxdd=round(res['maxdd'], 2), max_open=int(res['max_open']), lot=res['lot'])
    pf_p = T[T[:, 1] > 0, 1].sum() if len(T) else 0; pf_n = -T[T[:, 1] < 0, 1].sum() if len(T) else 0
    out['pf'] = round(float(pf_p / pf_n), 2) if pf_n > 0 else None
    # end balance of the current account = bal0 + net + bal0 * blows lost... simpler: track equity with refills
    ts = pd.to_datetime(T[:, 0], unit='s') if len(T) else pd.to_datetime([])
    s = pd.Series(T[:, 1] if len(T) else [], index=ts)
    idx_d = pd.date_range(pd.to_datetime(t0, unit='s').normalize(), pd.to_datetime(t1, unit='s').normalize(), freq='D')
    day = s.groupby(s.index.normalize()).sum().reindex(idx_d, fill_value=0.0)
    wk = day.groupby(pd.Grouper(freq='W-SUN')).sum()
    mo = day.groupby(pd.Grouper(freq='MS')).sum()
    out.update(worst_day=round(float(day.min()), 2), worst_day_date=str(day.idxmin().date()), best_day=round(float(day.max()), 2),
               losing_days=int((day < 0).sum()), days=int(len(day)), worst_week=round(float(wk.min()), 2), worst_week_date=str(wk.idxmin().date()),
               worst_month=round(float(mo.min()), 2), worst_month_date=str(mo.idxmin().strftime('%Y-%m')), losing_weeks=int((wk < 0).sum()),
               weeks=int(len(wk)), losing_months=int((mo < 0).sum()), months_n=int(len(mo)),
               weekly=[round(float(x), 2) for x in wk.values], week_dates=[str(x.date()) for x in wk.index],
               monthly=[round(float(x), 2) for x in mo.values], month_dates=[x.strftime('%Y-%m') for x in mo.index])
    # equity curve on the account (refills: a blow resets to bal0)
    eq = bal0; curve = []; bi = 0; bl = sorted(blows)
    for d, v in day.items():
        eq += v
        while bi < len(bl) and pd.to_datetime(bl[bi], unit='s').normalize() <= d:
            eq = bal0; bi += 1
        curve.append(round(eq, 2))
    out['curve'] = curve; out['ret_pct'] = round(net / bal0 * 100, 1); out['deposits'] = deposits
    return out

KS = [0.25, 0.5, 1.0, 2.0]; MS = [2, 4, 8]; LV = [5, 20]; MODES = [False, True]; RESETS = [0, 24]

def stage1(sym):
    D = load(sym); t0, t1 = int(D['t'][0]), int(D['t'][-1])
    split = pd.Timestamp('2026-06-01').timestamp()
    rows = []; paths = {}
    for k in KS:
        res = k * D['A5'] / 4
        paths[k] = build_path(D['t'].astype(np.float64), D['o'], D['h'], D['l'], D['c'], res)
        for m in MS:
            for lv in LV:
                for both in MODES:
                  for rs in RESETS:
                    r = run(D, paths[k], k, m, lv, both, D['vmin'], 1000.0, refill=True, reset_h=rs)
                    T = r['T']; a = T[:, 0] < split if len(T) else np.zeros(0, bool)
                    rows.append(dict(sym=sym, k=k, m=m, levels=lv, mode='both' if both else 'reopen', reset=rs, lot=D['vmin'], trades=len(T),
                                     net=round(float(T[:, 1].sum()), 2) if len(T) else 0.0, is_net=round(float(T[a, 1].sum()), 2) if len(T) else 0.0,
                                     oos_net=round(float(T[~a, 1].sum()), 2) if len(T) else 0.0, blown=len(r['blows']), maxdd=round(r['maxdd'], 2),
                                     max_open=r['max_open'], win=round(float((T[:, 1] > 0).mean() * 100), 1) if len(T) else 0.0,
                                     A5=D['A5'], spr=D['spr'], pv1=D['pv1'], vmin=D['vmin']))
    pd.DataFrame(rows).to_csv(os.path.join(OUT, f's1_{sym}.csv'), index=False)
    return rows

if __name__ == '__main__':
    for s in sys.argv[1:] or symbols():
        if os.path.exists(os.path.join(OUT, f's1_{s}.csv')): continue
        t = time.time(); stage1(s); print(s, round(time.time() - t, 1), flush=True)
