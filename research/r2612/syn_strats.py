"""Synthetic (volatility index) strategies, in dollars. Rules are kept simple enough to be the SAME in Python and in
the TradingView Pine script (tradingview/vol_zone_4h.pine), so the chart shows exactly what was tested.

  VZR-4H  "Vol Zone Rejection 4H"  - previous day / week high-low and recent 4H swing levels; a 4H candle wicks into a
                                     level from the right side and closes back with a rejection -> enter at that close
  VTR-4H  "Vol Trend Rider"        - direction of the index: 4H EMA20/EMA50 trend + daily close vs daily EMA20 agree;
                                     buy/sell the pullback to EMA20 that closes back with the trend
  VDB-D   "Vol Day Breakout"       - the day's direction: a 1H close beyond yesterday's high/low, with the 4H trend

Fills on 5m bars: stop and target in the same bar = stop. Costs: 1.3 x the median bar spread per round trip, and the
long/short swap of (volatility / 10)% a year (Deriv's spec: V90 -9%/yr) for each day held.
Money: $1,000 start, fixed risk per trade (default 2% of the starting balance = $20), no compounding."""
import os, sys, json, itertools, numpy as np, pandas as pd
from common import C, frames, cost_for, load_m5

def frames_tv(sym):
    """Bars on TradingView's clock for DERIV symbols: the trading day runs 17:00-17:00 New York, and 4H bars start
    at 17:00 New York (22:00 / 02:00 / ... UTC in winter), so the levels match what the chart shows."""
    df, pt = load_m5(sym)
    ny = pd.to_datetime(df.t, unit='s', utc=True).dt.tz_convert('America/New_York')
    # session clock: seconds since 17:00 New York of the session's start day
    sess = (ny - pd.Timedelta(hours=17)).dt.tz_localize(None)
    sess_s = (sess - pd.Timestamp('1970-01-01')).dt.total_seconds().astype(np.int64)
    utc_minus_sess = df.t.values - sess_s.values            # varies with DST
    fr = {300: df[['t', 'o', 'h', 'l', 'c']].copy()}
    for g in (900, 3600, 14400, 86400):
        k = (sess_s // g) * g
        grp = df.assign(k=k.values, off=utc_minus_sess).groupby('k')
        out = grp.agg(o=('o', 'first'), h=('h', 'max'), l=('l', 'min'), c=('c', 'last'), t0=('t', 'first'), off=('off', 'first'))
        out['t'] = out.index.values + out.off.values             # bar start in UTC
        fr[g] = out[['t', 'o', 'h', 'l', 'c']].reset_index(drop=True)
    return fr, df, pt

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'out')

def vol_of(sym):
    return float(sym.split('_')[1])

def ema(x, n): return pd.Series(x).ewm(span=n, adjust=False).mean().values

def htf_index(t_small_close, t_big, g_big):
    """index of the last BIG bar fully closed at each small-bar close time"""
    return np.searchsorted(t_big + g_big, t_small_close, side='right') - 1

def levels_4h(fr, piv=3, keep=6):
    """For every 4H bar j: the list of resistance and support levels known at its OPEN (no look-ahead)."""
    h4 = fr[14400]; d1 = fr[86400]
    t4, h, l, c = h4.t.values, h4.h.values, h4.l.values, h4.c.values
    n = len(t4)
    kd = htf_index(t4, d1.t.values, 86400)            # last completed day at the 4H bar's open
    wk = pd.to_datetime(d1.t + 43200, unit='s').dt.to_period('W')   # a session that opens Sunday evening is Monday's
    wg = d1.assign(wk=wk).groupby('wk').agg(h=('h', 'max'), l=('l', 'min'), t=('t', 'max'))
    wt = wg.t.values + 86400                           # week known once its last day closed
    kw = np.searchsorted(wt, t4, side='right') - 1
    res, sup = [], []
    ph, pl = [], []
    for j in range(n):
        # confirm pivots whose right side completed before bar j opens (pivot at j-1-piv)
        q = j - 1 - piv
        if q - piv >= 0:
            if h[q] == h[q - piv:q + piv + 1].max(): ph.append(h[q])
            if l[q] == l[q - piv:q + piv + 1].min(): pl.append(l[q])
        # drop swing levels a 4H close has gone through
        if j > 0:
            ph = [x for x in ph if c[j - 1] <= x][-keep:]
            pl = [x for x in pl if c[j - 1] >= x][-keep:]
        R = list(ph); S = list(pl)
        if kd[j] >= 0:
            R.append(d1.h.values[kd[j]]); S.append(d1.l.values[kd[j]])
            R.append(d1.l.values[kd[j]]); S.append(d1.h.values[kd[j]])   # day levels work both ways
        if kw[j] >= 0:
            R += [wg.h.values[kw[j]], wg.l.values[kw[j]]]; S += [wg.l.values[kw[j]], wg.h.values[kw[j]]]
        res.append(R); sup.append(S)
    return res, sup

def vzr_signals(fr, wick=0.5, tol=0.1):
    h4 = fr[14400]; o, h, l, c, t = h4.o.values, h4.h.values, h4.l.values, h4.c.values, h4.t.values
    A = C.atr(h4); res, sup = levels_4h(fr)
    d1 = fr[86400]; de = ema(d1.c.values, 20); kd = htf_index(t, d1.t.values, 86400)
    e50 = ema(c, 50)
    out = []
    for j in range(3, len(c)):
        rng = h[j] - l[j]
        if rng <= 0: continue
        up = h[j] - max(o[j], c[j]); dn = min(o[j], c[j]) - l[j]
        dtrend = int(np.sign(d1.c.values[kd[j]] - de[kd[j]])) if kd[j] >= 0 else 0
        sell_lv = [x for x in res[j] if h[j] >= x - tol * A[j] and c[j] < x and c[j - 1] < x]
        buy_lv = [x for x in sup[j] if l[j] <= x + tol * A[j] and c[j] > x and c[j - 1] > x]
        eng_s = c[j] < o[j] and c[j - 1] > o[j - 1] and c[j] <= o[j - 1] and o[j] >= c[j - 1]
        eng_b = c[j] > o[j] and c[j - 1] < o[j - 1] and c[j] >= o[j - 1] and o[j] <= c[j - 1]
        if sell_lv and (up >= wick * rng or eng_s):
            lv = max(sell_lv)
            nxt = [x for x in sup[j] if x < c[j]]
            out.append(dict(t=int(t[j] + 14400), s=-1, e=c[j], ext=max(h[j], lv), A=A[j], lvl=lv, nz=max(nxt) if nxt else None,
                            dtr=dtrend, t4=int(np.sign(c[j] - e50[j]))))
        if buy_lv and (dn >= wick * rng or eng_b):
            lv = min(buy_lv)
            nxt = [x for x in res[j] if x > c[j]]
            out.append(dict(t=int(t[j] + 14400), s=1, e=c[j], ext=min(l[j], lv), A=A[j], lvl=lv, nz=min(nxt) if nxt else None,
                            dtr=dtrend, t4=int(np.sign(c[j] - e50[j]))))
    return out

def vtr_signals(fr):
    h4 = fr[14400]; o, h, l, c, t = h4.o.values, h4.h.values, h4.l.values, h4.c.values, h4.t.values
    A = C.atr(h4); f, s = ema(c, 20), ema(c, 50)
    d1 = fr[86400]; de = ema(d1.c.values, 20); kd = htf_index(t, d1.t.values, 86400)
    out = []
    for j in range(60, len(c)):
        dtr = int(np.sign(d1.c.values[kd[j]] - de[kd[j]])) if kd[j] >= 0 else 0
        if f[j] > s[j] and dtr == 1 and l[j] <= f[j] and c[j] > f[j] and c[j] > o[j]:
            out.append(dict(t=int(t[j] + 14400), s=1, e=c[j], ext=l[max(0, j - 5):j + 1].min(), A=A[j], nz=None, dtr=dtr, t4=1))
        if f[j] < s[j] and dtr == -1 and h[j] >= f[j] and c[j] < f[j] and c[j] < o[j]:
            out.append(dict(t=int(t[j] + 14400), s=-1, e=c[j], ext=h[max(0, j - 5):j + 1].max(), A=A[j], nz=None, dtr=dtr, t4=-1))
    return out

def vdb_signals(fr):
    h1 = fr[3600]; o, h, l, c, t = h1.o.values, h1.h.values, h1.l.values, h1.c.values, h1.t.values
    A = C.atr(h1); d1 = fr[86400]; kd = htf_index(t, d1.t.values, 86400)
    h4 = fr[14400]; e4 = ema(h4.c.values, 50); k4 = htf_index(t, h4.t.values, 14400)   # last 4H closed at the 1H open
    out = []; done = set()
    for j in range(1, len(c)):
        if kd[j] < 0 or k4[j] < 0: continue
        day = int(kd[j]); dend = int(d1.t.values[kd[j]] + 2 * 86400)   # this session ends one day after yesterday's ended
        pdh, pdl = d1.h.values[kd[j]], d1.l.values[kd[j]]
        tr = int(np.sign(h4.c.values[k4[j]] - e4[k4[j]]))
        if (day, 1) not in done and tr == 1 and c[j] > pdh and c[j - 1] <= pdh:
            out.append(dict(t=int(t[j] + 3600), s=1, e=c[j], ext=max(pdl, l[max(0, j - 4):j + 1].min()), A=A[j], nz=None, dtr=tr, t4=tr, day=day, dend=dend)); done.add((day, 1))
        if (day, -1) not in done and tr == -1 and c[j] < pdl and c[j - 1] >= pdl:
            out.append(dict(t=int(t[j] + 3600), s=-1, e=c[j], ext=min(pdh, h[max(0, j - 4):j + 1].max()), A=A[j], nz=None, dtr=tr, t4=tr, day=day, dend=dend)); done.add((day, -1))
    return out

def simulate(fr, sig, cost, swap_yr, tp, hold_bars5, be=None, trend=None, buf=0.1, slmin=0.3, slmax=3.0, day_exit=False):
    """One position at a time. tp: R multiple, or 'zone' (next opposite level, at least 1R). Returns trade list."""
    m5 = fr[300]; o, h, l, c, t = m5.o.values, m5.h.values, m5.l.values, m5.c.values, m5.t.values
    t5c = t + 300
    out = []; busy_until = -1
    for e in sig:
        if e['t'] <= busy_until: continue
        if trend == 'daily' and e['dtr'] != e['s']: continue
        if trend == 'h4' and e['t4'] != e['s']: continue
        k0 = int(np.searchsorted(t5c, e['t']))
        if k0 >= len(t5c) or t5c[k0] != e['t']: continue
        s, en, A = e['s'], e['e'], e['A']
        stop = e['ext'] - s * buf * A; r = s * (en - stop)
        if r < slmin * A: stop = en - s * slmin * A; r = slmin * A
        if r > slmax * A: continue
        rr = r + cost / 2
        if tp == 'zone':
            if e['nz'] is None: continue
            Rz = s * (e['nz'] - en) / rr
            if Rz < 1.0: continue
            tgt = en + s * min(Rz, 5) * rr
        else:
            tgt = en + s * tp * rr
        cur = stop; st = k0 + 1; en_i = min(len(c), st + hold_bars5)
        if day_exit:
            en_i = min(en_i, int(np.searchsorted(t5c, e['dend'], side='right')))
        if st >= en_i: continue
        px = None; xi = en_i - 1; how = 'T'
        for i in range(st, en_i):
            if (l[i] <= cur) if s == 1 else (h[i] >= cur):
                px, xi, how = cur, i, ('L' if cur == stop else 'B'); break
            if (h[i] >= tgt) if s == 1 else (l[i] <= tgt):
                px, xi, how = tgt, i, 'W'; break
            if be and cur == stop and s * ((h[i] if s == 1 else l[i]) - en) >= be * rr:
                cur = en + s * cost
        if px is None: px = c[xi]
        days = (t5c[xi] - e['t']) / 86400
        swap_price = swap_yr / 100 / 365 * en * days
        R = (s * (px - en) - cost - swap_price) / rr
        out.append(dict(t=e['t'], x=int(t5c[xi]), s=s, R=float(R), how=how, e=float(en), sl=float(stop), tp=float(tgt), px=float(px),
                        risk_price=float(rr)))
        busy_until = int(t5c[xi])
    return out

def lots_for(rr, risk, vmin, step):
    """Lots that risk `risk` dollars over `rr` price (contract size 1, $1 per point per lot), rounded down to the
    broker's step, but never under the broker's minimum lot (then the trade risks more than `risk`)."""
    raw = np.floor(risk / rr / step + 1e-9) * step
    return np.maximum(raw, vmin)

def money(trades, start=1000.0, risk=20.0, t_split=None, vmin=0.0, step=0.0):
    if not trades: return dict(n=0)
    R = np.array([x['R'] for x in trades])
    rr = np.array([x['risk_price'] for x in trades])
    lots = lots_for(rr, risk, vmin, step) if step else risk / rr
    pnl = R * rr * lots                   # dollars
    for x, lt, p in zip(trades, lots, pnl): x['lots'] = float(lt); x['usd'] = float(p)
    eq = start + np.cumsum(pnl); peak = np.maximum.accumulate(np.r_[start, eq])[1:]
    dd = float(((peak - eq) / peak).max() * 100)
    wins = (R > 0.02).mean(); pf = pnl[pnl > 0].sum() / max(1e-9, -pnl[pnl < 0].sum())
    T = np.array([x['t'] for x in trades]); weeks = max(1.0, (T[-1] - T[0]) / 604800)
    st = mx = 0
    for x in R:
        st = st + 1 if x < -0.02 else 0; mx = max(mx, st)
    out = dict(n=int(len(R)), per_week=round(len(R) / weeks, 1), win=round(float(wins), 3), net=round(float(pnl.sum()), 0),
               ret_pct=round(float(pnl.sum() / start * 100), 1), dd_pct=round(dd, 1), pf=round(float(pf), 2), avg_r=round(float(R.mean()), 3),
               worst_run=int(mx), avg_risk_usd=round(float((rr * lots).mean()), 1), avg_lots=round(float(lots.mean()), 3))
    if t_split:
        a = pnl[T < t_split]; b = pnl[T >= t_split]
        out.update(h1=round(float(a.sum()), 0), h2=round(float(b.sum()), 0), n1=int(len(a)), n2=int(len(b)))
    return out

GRID = {
    'VZR-4H': dict(tp=[0.5, 1.0, 1.5, 2.0, 'zone'], hold=[('day', 288), ('week', 288 * 5)], be=[None, 1.0], trend=[None, 'daily', 'h4']),
    'VTR-4H': dict(tp=[1.0, 1.5, 2.0, 3.0], hold=[('day', 288), ('week', 288 * 5)], be=[None, 1.0], trend=[None]),
    'VDB-D': dict(tp=[0.5, 1.0, 1.5, 2.0], hold=[('day', 288)], be=[None, 1.0], trend=[None]),
}
SPLIT = pd.Timestamp('2026-07-01').timestamp()

def run(sym):
    from common import SPECS
    sp = SPECS.get(sym.replace('_', ' '), {})
    vmin, step = float(sp.get('volume_min', 0.01)), float(sp.get('volume_step', 0.01))
    fr, df, pt = frames_tv(sym)
    cost = cost_for(sym, df, pt); sw = vol_of(sym.replace('Volatility_', 'V_')) / 10
    sigs = {'VZR-4H': vzr_signals(fr), 'VTR-4H': vtr_signals(fr), 'VDB-D': vdb_signals(fr)}
    rows = []; trades = {}
    for name, g in GRID.items():
        for tp, (hn, hb), be, tr in itertools.product(g['tp'], g['hold'], g['be'], g['trend']):
            tl = simulate(fr, sigs[name], cost, sw, tp, hb, be=be, trend=tr, day_exit=(name == 'VDB-D'))
            m = money(tl, t_split=SPLIT, vmin=vmin, step=step)
            key = f"{name}|tp={tp}|{hn}|be={be}|trend={tr}"
            rows.append(dict(sym=sym, strat=name, tp=str(tp), hold=hn, be=str(be), trend=str(tr), **m)); trades[key] = tl
    return rows, trades

if __name__ == '__main__':
    import pickle
    syms = sys.argv[1:]
    allrows = []
    for s in syms:
        rows, tr = run(s); allrows += rows
        pickle.dump(tr, open(os.path.join(OUT, f'syn_{s}.pkl'), 'wb'))
        pd.DataFrame(allrows).to_csv(os.path.join(OUT, f'syn_{syms[0]}_{len(syms)}.csv'), index=False)
        print(s, len(rows), flush=True)
