"""Video 1 (SammybrainFx, V100 sniper entry, SMC) as a backtest.

HTF (1H): structure via BOS/CHoCH; POI = the order block (+FVG) of the leg that broke structure.
Wait for price to tap the POI. Then on the LTF (5m): CHoCH = close beyond the last LTF swing that led
into the zone; the small LTF OB that caused the CHoCH is the entry (limit order at its edge).
SL beyond the LTF OB (or the HTF zone); TP = the previous HTF high/low (the leg extreme = liquidity).

Bearish setups run on mirrored prices (h -> -l, l -> -h) through the same bullish code.
"""
import numpy as np
from core import SPECS, resample, structure, pivots, ob_of_leg

DEF = dict(htf=3600, n_htf=3, n_ltf=2, need_fvg=True, kinds=('BOS', 'CHOCH'), with_trend=True,
           sl='ltf', sl_buf=0.25, entry='edge', tp='ext', tp_r=0.0, min_rr=0.0,
           watch_h=24, limit_h=24, zone_age_h=24 * 10, max_hold_h=0, be_r=0.0, one_attempt=True)


def last_idx(flags, n):
    """out[i] = most recent j with flags[j] and j + n <= i (confirmed by bar i), else -1."""
    out = np.full(len(flags), -1, np.int64)
    last = -1
    for i in range(len(flags)):
        j = i - n
        if j >= 0 and flags[j]:
            last = j
        out[i] = last
    return out


def run(m5, sym, p=None, keep_zones=False):
    p = {**DEF, **(p or {})}
    cost = SPECS[sym][0]
    t = m5.time.values
    O = {1: m5.open.values, -1: -m5.open.values}
    H = {1: m5.high.values, -1: -m5.low.values}
    L = {1: m5.low.values, -1: -m5.high.values}
    C = {1: m5.close.values, -1: -m5.close.values}
    ph, pl = pivots(m5.high.values, m5.low.values, p['n_ltf'])
    LSH = {1: last_idx(ph, p['n_ltf']), -1: last_idx(pl, p['n_ltf'])}

    htf = resample(m5, p['htf'])
    ev, _, _ = structure(htf, p['n_htf'])
    hh = {1: htf.high.values, -1: -htf.low.values}
    ev = [e for e in ev if e['kind'] in p['kinds'] and (not p['need_fvg'] or e['fvg'])]
    ev.sort(key=lambda e: e['t_close'])
    allev = sorted(structure(htf, p['n_htf'])[0], key=lambda e: e['t_close'])

    zones = []; zlog = []
    ei = 0; ai = 0; trend = 0
    state = None   # ('watch', z, t0, desc) | ('pend', z, E, SL, TP, t_set) | ('pos', ...)
    trades = []
    N = len(t)
    for i in range(N):
        T = t[i]
        while ai < len(allev) and allev[ai]['t_close'] <= T:
            trend = allev[ai]['d']; ai += 1
        while ei < len(ev) and ev[ei]['t_close'] <= T:
            e = ev[ei]; ei += 1
            d = e['d']
            lo, hi = e['ob'] if d > 0 else (-e['ob'][1], -e['ob'][0])
            ext = hh[d][e['base']:e['i'] + 1].max()
            z = dict(d=d, lo=lo, hi=hi, t=T, ext=ext, ext_i=i, kind=e['kind'], ev=e)
            zones.append(z)
            if keep_zones:
                zlog.append(z)
        # zones: invalidation / tap
        keep = []
        for z in zones:
            d = z['d']
            if T - z['t'] > p['zone_age_h'] * 3600:
                continue
            if L[d][i] <= z['hi']:
                z['tap_t'] = T
                ok = (not p['with_trend'] or trend == d)
                if state is None and ok:
                    state = ('watch', z, i, z['ext_i'])
                continue
            if H[d][i] > z['ext']:
                z['ext'] = H[d][i]; z['ext_i'] = i
            keep.append(z)
        zones = keep

        if state is None:
            continue
        kind = state[0]
        if kind == 'watch':
            _, z, t0, desc = state
            d = z['d']
            if C[d][i] < z['lo'] or i - t0 > p['watch_h'] * 12:
                state = None; continue
            j = LSH[d][i]
            if j >= desc and j >= 0 and i > t0 and C[d][i] > H[d][j]:
                lo, hi, obi, k = ob_of_leg(O[d], H[d], L[d], C[d], j, i, 1)
                if p['entry'] == 'edge':
                    E = hi
                elif p['entry'] == 'mid':
                    E = (lo + hi) / 2
                else:
                    E = C[d][i]
                buf = p['sl_buf'] * (hi - lo) + cost
                SL = (lo if p['sl'] == 'ltf' else min(lo, z['lo'])) - buf
                if p['tp'] == 'ext':
                    TP = z['ext']
                else:
                    TP = E + p['tp_r'] * (E - SL)
                risk = E - SL
                if risk <= 0 or TP - E < max(p['min_rr'] * risk, cost):
                    state = None; continue
                z['setup'] = dict(t_tap=int(t[t0]), t_choch=int(T), choch=H[d][j] * d, ob=(lo * d, hi * d),
                                  E=E * d, SL=SL * d, TP=TP * d, zone=(z['lo'] * d, z['hi'] * d), t_zone=int(z['t']))
                if p['entry'] == 'market':
                    state = ('pos', z, E, SL, TP, i, T, risk, False)
                else:
                    state = ('pend', z, E, SL, TP, i)
            continue
        if kind == 'pend':
            _, z, E, SL, TP, ts = state
            d = z['d']
            if H[d][i] >= TP or i - ts > p['limit_h'] * 12 or C[d][i] < SL:
                state = None; continue
            if L[d][i] <= E:
                fill = min(O[d][i], E)
                risk = fill - SL
                if L[d][i] <= SL:
                    trades.append(dict(t_in=T, t_out=T, d=d, r=(SL - fill - cost) / risk, risk=risk, sym=sym,
                                       kind=z['kind'], why='sl', **z['setup']))
                    state = None
                else:
                    state = ('pos', z, fill, SL, TP, i, T, risk, False)
            continue
        if kind == 'pos':
            _, z, E, SL, TP, ts, tin, risk, moved = state
            d = z['d']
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
                trades.append(dict(t_in=tin, t_out=T, d=d, r=(ex[0] - E - cost) / risk, risk=risk, sym=sym,
                                   kind=z['kind'], why=ex[1], **z['setup']))
                state = None
            elif p['be_r'] and not moved and H[d][i] - E >= p['be_r'] * risk:
                state = ('pos', z, E, E + cost, TP, ts, tin, risk, True)
    return (trades, zlog) if keep_zones else trades
