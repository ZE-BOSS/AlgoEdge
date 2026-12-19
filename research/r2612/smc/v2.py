"""Video 2 (Hanre Retief, "My Volatility 75 Masterclass 2026") as a backtest.

Leg = the last structure leg on the HTF (base of the break -> highest high since, extended while it runs).
Area of interest = order blocks / FVGs of that leg that sit inside the 50%-91% retracement of the leg and
have NOT been retested yet.

mode 'sweep'   (Part B, Deriv V75, 15m -> 5m): once price is in the area, wait on the 5m for a liquidity
               sweep of a prior 5m low, then a change of structure (close above the last 5m high); the new
               5m leg's OB/FVG inside its own 50-91% is the limit entry. SL below the sweep low,
               TP the previous HTF high.
mode 'tap'     (Part A, 5m only): limit at the top of the area. SL beyond the leg's 100% with room,
               TP the previous high/low (leg 0%).
mode 'confirm' (Part A with M/W / engulfing): in the area, wait for a 5m change of structure, enter at
               the close. SL beyond the low of the pullback, TP the previous high/low.
Bearish setups run on mirrored prices.
"""
import numpy as np
from core import SPECS, resample, structure, pivots, ob_of_leg
from v1 import last_idx

DEF = dict(htf=900, n_htf=3, n_ltf=2, mode='sweep', fib_lo=0.5, fib_hi=0.91, need_zone=True,
           untested=True, watch_h=24, limit_h=12, sl_buf=0.05, tp='ext', tp_r=0.0, min_rr=0.0,
           max_hold_h=0, kinds=('BOS', 'CHOCH'), be_r=0.0)


def zones_in(o, h, l, c, a, b, d_unused=1, untested=True):
    """Bullish OB (bearish candle j followed by a close above its high within 3 bars) and bullish FVG
    zones inside bars a..b on (possibly mirrored) arrays. Untested = no later low back into the zone
    after the displacement. Returns list of (lo, hi)."""
    out = []
    for j in range(a, b + 1):
        if c[j] < o[j]:
            disp = -1
            for k in range(j + 1, min(j + 4, b + 1)):
                if c[k] > h[j]:
                    disp = k; break
            if disp > 0:
                if not untested or disp + 1 > b or l[disp + 1:b + 1].min() > h[j]:
                    out.append((l[j], h[j]))
        if a < j < b and l[j + 1] > h[j - 1]:
            lo, hi = h[j - 1], l[j + 1]
            if not untested or j + 2 > b or l[j + 2:b + 1].min() > lo:
                out.append((lo, hi))
    return out


def run(m5, sym, p=None):
    p = {**DEF, **(p or {})}
    cost = SPECS[sym][0]
    t = m5.time.values
    O = {1: m5.open.values, -1: -m5.open.values}
    H = {1: m5.high.values, -1: -m5.low.values}
    L = {1: m5.low.values, -1: -m5.high.values}
    C = {1: m5.close.values, -1: -m5.close.values}
    ph, pl = pivots(m5.high.values, m5.low.values, p['n_ltf'])
    LSH = {1: last_idx(ph, p['n_ltf']), -1: last_idx(pl, p['n_ltf'])}
    LSL = {1: last_idx(pl, p['n_ltf']), -1: last_idx(ph, p['n_ltf'])}

    htf = m5 if p['htf'] == 300 else resample(m5, p['htf'])
    ev, _, _ = structure(htf, p['n_htf'])
    ev = [e for e in ev if e['kind'] in p['kinds']]
    ev.sort(key=lambda e: e['t_close'])
    hO = {1: htf.open.values, -1: -htf.open.values}
    hH = {1: htf.high.values, -1: -htf.low.values}
    hL = {1: htf.low.values, -1: -htf.high.values}
    hC = {1: htf.close.values, -1: -htf.close.values}
    ht = htf.time.values
    step = p['htf']

    leg = None
    state = None
    trades = []
    ei = 0
    def step_leg(leg, i, T):
        nonlocal state
        d = leg['d']
        if C[d][i] < leg['L']:
            return None
        if leg['phase'] == 'run':
            if H[d][i] > leg['Hx']:
                leg['Hx'] = H[d][i]; leg['Hi'] = i
            R = leg['Hx'] - leg['L']
            top = leg['Hx'] - p['fib_lo'] * R
            if L[d][i] <= top and i > leg['Hi']:
                bot = leg['Hx'] - p['fib_hi'] * R
                nb = int(np.searchsorted(ht, T - step, side='right'))   # completed HTF bars
                zs = zones_in(hO[d], hH[d], hL[d], hC[d], leg['base'], max(leg['base'], nb - 1),
                              untested=p['untested']) if nb > leg['base'] else []
                zs = [z for z in zs if z[1] >= bot and z[0] <= top]
                if zs:
                    leg['atop'] = min(top, max(z[1] for z in zs))
                elif p['need_zone']:
                    leg['phase'] = 'dead'; return leg
                else:
                    leg['atop'] = top
                leg['phase'] = 'armed'; leg['bot'] = bot
        if leg['phase'] == 'armed' and L[d][i] <= leg['atop']:
            leg['phase'] = 'used'
            if state is not None:
                return leg
            if p['mode'] == 'tap':
                E = leg['atop']
                SL = leg['L'] - p['sl_buf'] * (leg['Hx'] - leg['L']) - cost
                TP = leg['Hx'] if p['tp'] == 'ext' else E + p['tp_r'] * (E - SL)
                if TP - E >= max(cost, p['min_rr'] * (E - SL)):
                    fill = min(O[d][i], E)
                    if L[d][i] <= SL:
                        trades.append(dict(t_in=T, t_out=T, d=d, r=(SL - fill - cost) / (fill - SL),
                                           risk=fill - SL, sym=sym, why='sl'))
                    else:
                        state = ('pos', d, fill, SL, TP, i, T, fill - SL, False)
                return leg
            state = ('area', d, i, leg['Hi'], -1, dict(leg))
        return leg

    for i in range(len(t)):
        T = t[i]
        while ei < len(ev) and ev[ei]['t_close'] <= T:
            e = ev[ei]; ei += 1
            d = e['d']
            leg = dict(d=d, L=hL[d][e['base']], base=e['base'], Hx=hH[d][e['base']:e['i'] + 1].max(),
                       Hi=i, kind=e['kind'], phase='run')
        if leg is not None:
            leg = step_leg(leg, i, T)
        if state is None:
            continue
        kind = state[0]
        if kind == 'area':
            _, d, ta, hi_i, sw, lg = state
            if i - ta > p['watch_h'] * 12 or C[d][i] < lg['L']:
                state = None; continue
            if p['mode'] == 'confirm':
                j = LSH[d][i]
                if j >= hi_i and i > ta and C[d][i] > H[d][j]:
                    lowk = ta + int(np.argmin(L[d][ta:i + 1]))
                    E = C[d][i]; SL = L[d][lowk] - p['sl_buf'] * (lg['Hx'] - lg['L']) - cost
                    TP = lg['Hx'] if p['tp'] == 'ext' else E + p['tp_r'] * (E - SL)
                    if E - SL > 0 and TP - E >= max(cost, p['min_rr'] * (E - SL)):
                        state = ('pos', d, E, SL, TP, i, T, E - SL, False)
                    else:
                        state = None
                continue
            # mode sweep
            if sw < 0:
                j = LSL[d][i]
                if j >= hi_i and L[d][i] < L[d][j]:
                    state = ('area', d, ta, hi_i, i, lg)
                continue
            j = LSH[d][i]
            if j >= hi_i and C[d][i] > H[d][j]:
                k = ta + int(np.argmin(L[d][ta:i + 1]))
                hi5 = H[d][k:i + 1].max(); lo5 = L[d][k]
                R5 = hi5 - lo5
                top5 = hi5 - p['fib_lo'] * R5; bot5 = hi5 - p['fib_hi'] * R5
                zs = zones_in(O[d], H[d], L[d], C[d], k, i, untested=False)
                zs = [z for z in zs if z[1] >= bot5 and z[0] <= top5]
                if not zs and p['need_zone']:
                    state = None; continue
                E = min(top5, max(z[1] for z in zs)) if zs else top5
                SL = lo5 - p['sl_buf'] * R5 - cost
                TP = lg['Hx'] if p['tp'] == 'ext' else E + p['tp_r'] * (E - SL)
                if E - SL > 0 and TP - E >= max(cost, p['min_rr'] * (E - SL)):
                    state = ('pend', d, E, SL, TP, i)
                else:
                    state = None
            continue
        if kind == 'pend':
            _, d, E, SL, TP, ts = state
            if H[d][i] >= TP or i - ts > p['limit_h'] * 12 or C[d][i] < SL:
                state = None; continue
            if L[d][i] <= E:
                fill = min(O[d][i], E); risk = fill - SL
                if L[d][i] <= SL:
                    trades.append(dict(t_in=T, t_out=T, d=d, r=(SL - fill - cost) / risk, risk=risk, sym=sym, why='sl'))
                    state = None
                else:
                    state = ('pos', d, fill, SL, TP, i, T, risk, False)
            continue
        if kind == 'pos':
            _, d, E, SL, TP, ts, tin, risk, moved = state
            if i == ts:
                continue
            ex = None
            if L[d][i] <= SL:
                ex = (min(O[d][i], SL), 'sl')
            elif H[d][i] >= TP:
                ex = (TP, 'tp')
            elif p['max_hold_h'] and i - ts >= p['max_hold_h'] * 12:
                ex = (C[d][i], 'time')
            if ex:
                trades.append(dict(t_in=tin, t_out=T, d=d, r=(ex[0] - E - cost) / risk, risk=risk, sym=sym, why=ex[1]))
                state = None
            elif p['be_r'] and not moved and H[d][i] - E >= p['be_r'] * risk:
                state = ('pos', d, E, E + cost, TP, ts, tin, risk, True)
    return trades
