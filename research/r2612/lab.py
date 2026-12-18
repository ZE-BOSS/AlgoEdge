"""Component lab (Dec 2026, second pass). Every strategy is taken apart into its pieces and the pieces are tested alone
and in every combination, per asset.

  Entry time frame  E : 4H (swing), 1H (intraday), 15m ("sniper", @tradinggeek_ / Satomi), 5m ("scalper", MSS only)
  Trend filter      F : none | daily EMA20 | daily structure (BOS bias) | 4H structure (HH/HL) | 4H EMA20/50 |
                        top-down = daily structure AND 4H structure | daily EMA20 AND 4H structure
  Zone              Z : sw4  last 6 unbroken 4H swing highs/lows (the "higher low" in an up trend, "lower high" down)
                        pdw  previous day / week high and low (WICKWALL)
                        obf  4H order block followed by a fair value gap (a strong one: gap >= 0.25 ATR)
                        dbos 4H order block whose leg broke 2+ swings (Satomi "double break of structure")
                        any  any of the four
  Confirmation      T : touch  price trades into the zone and the candle closes back on the right side
                        wick   + rejection wick >= 50% of the candle        pin   wick >= 60%, body <= 30%
                        engulf engulfing candle                             star  morning / evening star
                        dbl    double bottom / top on the entry TF at the zone
                        ql     QL dip-buy trigger at the zone: 3 lower closes, or cumulative RSI(2) < 35, or the close in
                               the bottom 20% of the candle (sell: the mirror) - entry on that close, no rejection needed
                        mss    Satomi entry: after the tap, a close beyond the last entry-TF swing (market-structure shift)
  Exit              X : 1R, 1.5R, 2R, 3R or the next opposite zone (1-5R) | out after a day or a week | breakeven at +1R

Fills on 5m bars, stop and target in the same bar = stop. Costs: forex/gold/indices as in the first report, synthetics
1.3 x median spread + Deriv swap. One position at a time per setup. No look-ahead: zones and trend are what was known
when the entry candle opened; swings are confirmed 3 (4H) or 2 (entry TF) candles later."""
import os, sys, pickle, time, numpy as np, pandas as pd
from common import C, frames, cost_for, SPECS
from slp import bias_series, order_blocks, pivots
from syn_strats import frames_tv, ema, htf_index, lots_for

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'out', 'lab')
os.makedirs(OUT, exist_ok=True)
ZB = {'sw4': 1, 'pdw': 2, 'obf': 4, 'dbos': 8}
TB = {'touch': 1, 'wick': 2, 'pin': 4, 'engulf': 8, 'star': 16, 'dbl': 32, 'ql': 64, 'mss': 128}
TARGETS = [1.0, 1.5, 2.0, 3.0, 'z']
HOLDS = {'day': 288, 'week': 1440}

def is_syn(sym): return sym.startswith('Volatility')

# ---------------------------------------------------------------- 4H zone snapshots
def zone_snapshots(fr, g4=14400):
    """For each 4H bar j: the zones known at its CLOSE (usable from bar j+1 on).
    Returns list of dicts {sup: [(lv,bits)], res: [(lv,bits)], dband: [(bot,top,bits)], sband: [(bot,top,bits)]}"""
    h4 = fr[g4]; o, h, l, c, t = h4.o.values, h4.h.values, h4.l.values, h4.c.values, h4.t.values
    A = C.atr(h4); n = len(c)
    d1 = fr[86400]
    kd = htf_index(t + g4, d1.t.values, 86400)                          # last day closed at this 4H close
    wk = pd.to_datetime(d1.t + 43200, unit='s').dt.to_period('W')
    wg = d1.assign(wk=wk).groupby('wk').agg(h=('h', 'max'), l=('l', 'min'), t=('t', 'max'))
    kw = np.searchsorted(wg.t.values + 86400, t + g4, side='right') - 1
    # Satomi double-BOS order blocks
    dz = order_blocks(h4, g4, k=2, minbreaks=2)
    ph, pl = [], []; obd, obs = [], []; dbd, dbs = [], []; di = 0
    snaps = []
    for j in range(n):
        q = j - 3
        if q - 3 >= 0:
            if h[q] == h[q - 3:q + 4].max(): ph.append(h[q])
            if l[q] == l[q - 3:q + 4].min(): pl.append(l[q])
        ph = [x for x in ph if c[j] <= x][-6:]; pl = [x for x in pl if c[j] >= x][-6:]
        # OB + FVG: candle j-2 opposite colour, gap between j-2 and j
        if j >= 2:
            a = j - 2
            if c[a] < o[a] and l[j] - h[a] >= 0.25 * A[j] and c[j - 1] > o[j - 1]:
                obd.append((l[a], h[a]))
            if c[a] > o[a] and l[a] - h[j] >= 0.25 * A[j] and c[j - 1] < o[j - 1]:
                obs.append((l[a], h[a]))
        obd = [z for z in obd if c[j] >= z[0]][-6:]; obs = [z for z in obs if c[j] <= z[1]][-6:]
        while di < len(dz) and dz[di]['born'] <= t[j] + g4:
            z = dz[di]; (dbd if z['side'] == 1 else dbs).append((z['bot'], z['top'])); di += 1
        dbd = [z for z in dbd if c[j] >= z[0] - 0.25 * A[j]][-6:]; dbs = [z for z in dbs if c[j] <= z[1] + 0.25 * A[j]][-6:]
        sup = [(x, 1) for x in pl]; res = [(x, 1) for x in ph]
        if kd[j] >= 0:
            dh, dl = d1.h.values[kd[j]], d1.l.values[kd[j]]
            sup += [(dl, 2), (dh, 2)]; res += [(dh, 2), (dl, 2)]
        if kw[j] >= 0:
            sup += [(wg.l.values[kw[j]], 2), (wg.h.values[kw[j]], 2)]; res += [(wg.h.values[kw[j]], 2), (wg.l.values[kw[j]], 2)]
        snaps.append(dict(sup=sup, res=res, dband=[(a, b, 4) for a, b in obd] + [(a, b, 8) for a, b in dbd],
                          sband=[(a, b, 4) for a, b in obs] + [(a, b, 8) for a, b in dbs], A=A[j]))
    return snaps, t + g4

# ---------------------------------------------------------------- trend features at a time
def trend_features(fr, g4=14400):
    d1 = fr[86400]; h4 = fr[g4]
    de = ema(d1.c.values, 20); dsig = np.sign(d1.c.values - de)
    tdb, dms = bias_series(d1, 86400, k=2)               # known at day close
    t4b, h4ms = bias_series(h4, g4, k=2)
    e20, e50 = ema(h4.c.values, 20), ema(h4.c.values, 50); h4e = np.sign(e20 - e50)
    return dict(dt=d1.t.values + 86400, dsig=dsig, dms=dms, t4=h4.t.values + g4, h4ms=h4ms, h4e=h4e)

def trend_at(TF, tt):
    kd = np.searchsorted(TF['dt'], tt, side='right') - 1; k4 = np.searchsorted(TF['t4'], tt, side='right') - 1
    g = lambda a, k: np.where(k >= 0, a[np.maximum(k, 0)], 0).astype(int)
    return g(TF['dsig'], kd), g(TF['dms'], kd), g(TF['h4ms'], k4), g(TF['h4e'], k4)

# ---------------------------------------------------------------- candidates on one entry TF
def cum_rsi2(c):
    d = np.diff(c, prepend=c[0]); up = np.maximum(d, 0); dn = np.maximum(-d, 0)
    au = pd.Series(up).ewm(alpha=0.5, adjust=False).mean().values; ad = pd.Series(dn).ewm(alpha=0.5, adjust=False).mean().values
    rsi = 100 - 100 / (1 + au / np.maximum(ad, 1e-12)); return rsi + np.r_[rsi[0], rsi[:-1]]

def candidates(fr, E, snaps, t4c, mss_only=False):
    df = fr[E]; o, h, l, c, t = df.o.values, df.h.values, df.l.values, df.c.values, df.t.values
    AE = C.atr(df); n = len(c); rng = h - l; body = np.abs(c - o)
    up = h - np.maximum(o, c); dn = np.minimum(o, c) - l
    ph, pl = pivots(h, l, 2)
    cr = cum_rsi2(c)
    down3 = np.zeros(n, bool); up3 = np.zeros(n, bool)
    for j in range(3, n):
        down3[j] = c[j] < c[j - 1] < c[j - 2] < c[j - 3]; up3[j] = c[j] > c[j - 1] > c[j - 2] > c[j - 3]
    k4 = np.searchsorted(t4c, t, side='right') - 1          # 4H zones known when the E bar opens
    rows = []; taps = []
    last_ph = None; last_pl = None; recent_pl = []; recent_ph = []
    for j in range(3, n):
        q = j - 2
        if ph[q]: last_ph = h[q]; recent_ph.append((q, h[q]))
        if pl[q]: last_pl = l[q]; recent_pl.append((q, l[q]))
        if k4[j] < 0: continue
        Z = snaps[k4[j]]; A4 = Z['A']
        if A4 <= 0 or rng[j] <= 0: continue
        for s in (1, -1):
            bits = 0; lvl = None
            if s == 1:
                for lv, b in Z['sup']:
                    if l[j] <= lv + 0.1 * A4 and c[j] > lv and c[j - 1] > lv:
                        bits |= b; lvl = lv if lvl is None else min(lvl, lv)
                for bot, top, b in Z['dband']:
                    if l[j] <= top and c[j] > bot and c[j - 1] > top:
                        bits |= b; lvl = bot if lvl is None else min(lvl, bot)
            else:
                for lv, b in Z['res']:
                    if h[j] >= lv - 0.1 * A4 and c[j] < lv and c[j - 1] < lv:
                        bits |= b; lvl = lv if lvl is None else max(lvl, lv)
                for bot, top, b in Z['sband']:
                    if h[j] >= bot and c[j] < top and c[j - 1] < bot:
                        bits |= b; lvl = top if lvl is None else max(lvl, top)
            # QL dip at a zone: the close may sit inside the zone (no close-back needed), level not broken by > 0.3 ATR
            qbits = 0
            if s == 1:
                for lv, b in Z['sup']:
                    if l[j] <= lv + 0.1 * A4 and c[j] > lv - 0.3 * A4 and c[j - 1] > lv: qbits |= b
                for bot, top, b in Z['dband']:
                    if l[j] <= top and c[j] > bot - 0.3 * A4 and c[j - 1] > top: qbits |= b
                qdip = down3[j] or cr[j] < 35 or (c[j] - l[j]) <= 0.2 * rng[j]
            else:
                for lv, b in Z['res']:
                    if h[j] >= lv - 0.1 * A4 and c[j] < lv + 0.3 * A4 and c[j - 1] < lv: qbits |= b
                for bot, top, b in Z['sband']:
                    if h[j] >= bot and c[j] < top + 0.3 * A4 and c[j - 1] < bot: qbits |= b
                qdip = up3[j] or cr[j] > 165 or (h[j] - c[j]) <= 0.2 * rng[j]
            nz = None
            if bits or qbits:
                if s == 1:
                    cand = [lv for lv, _ in Z['res'] if lv > c[j]] + [bot for bot, top, _ in Z['sband'] if bot > c[j]]
                    nz = min(cand) if cand else None
                else:
                    cand = [lv for lv, _ in Z['sup'] if lv < c[j]] + [top for bot, top, _ in Z['dband'] if top < c[j]]
                    nz = max(cand) if cand else None
            if qbits and qdip and not mss_only:
                ext = (min(l[j], lvl) if lvl is not None else l[j]) if s == 1 else (max(h[j], lvl) if lvl is not None else h[j])
                rows.append((j, s, c[j], ext - s * 0.25 * A4, qbits, TB['ql'], nz, AE[j], A4))
            if not bits: continue
            tb = TB['touch']
            if s == 1:
                if dn[j] >= 0.5 * rng[j]: tb |= TB['wick']
                if dn[j] >= 0.6 * rng[j] and body[j] <= 0.3 * rng[j]: tb |= TB['pin']
                if c[j] > o[j] and c[j - 1] < o[j - 1] and c[j] >= o[j - 1] and o[j] <= c[j - 1]: tb |= TB['engulf']
                if (c[j - 2] < o[j - 2] and abs(c[j - 2] - o[j - 2]) >= 0.5 * (h[j - 2] - l[j - 2]) and body[j - 1] <= 0.5 * abs(c[j - 2] - o[j - 2])
                        and c[j] > o[j] and c[j] > (o[j - 2] + c[j - 2]) / 2): tb |= TB['star']
                if any(6 <= j - qq <= 60 and abs(v - l[j]) <= 0.3 * AE[j] for qq, v in recent_pl[-8:]) and c[j] > o[j]: tb |= TB['dbl']
                ext = min(l[j], l[j - 1]) if tb & TB['star'] else l[j]
            else:
                if up[j] >= 0.5 * rng[j]: tb |= TB['wick']
                if up[j] >= 0.6 * rng[j] and body[j] <= 0.3 * rng[j]: tb |= TB['pin']
                if c[j] < o[j] and c[j - 1] > o[j - 1] and c[j] <= o[j - 1] and o[j] >= c[j - 1]: tb |= TB['engulf']
                if (c[j - 2] > o[j - 2] and abs(c[j - 2] - o[j - 2]) >= 0.5 * (h[j - 2] - l[j - 2]) and body[j - 1] <= 0.5 * abs(c[j - 2] - o[j - 2])
                        and c[j] < o[j] and c[j] < (o[j - 2] + c[j - 2]) / 2): tb |= TB['star']
                if any(6 <= j - qq <= 60 and abs(v - h[j]) <= 0.3 * AE[j] for qq, v in recent_ph[-8:]) and c[j] < o[j]: tb |= TB['dbl']
                ext = max(h[j], h[j - 1]) if tb & TB['star'] else h[j]
            if not mss_only:
                rows.append((j, s, c[j], ext - s * 0.1 * AE[j], bits, tb, nz, AE[j], A4))
            taps.append(dict(j=j, s=s, bits=bits, ext=ext, ext0=ext, mss=(last_ph if s == 1 else last_pl), nz=nz, A4=A4))
    # MSS entries: within 16 entry-TF candles of a tap, a close beyond the swing that stood at the tap
    act = []; ti = 0
    taps.sort(key=lambda x: x['j'])
    for j in range(n):
        while ti < len(taps) and taps[ti]['j'] == j:
            if taps[ti]['mss'] is not None: act.append(dict(taps[ti]))
            ti += 1
        keep = []
        for z in act:
            if z['j'] == j: keep.append(z); continue
            s = z['s']; z['ext'] = min(z['ext'], l[j]) if s == 1 else max(z['ext'], h[j])
            if j - z['j'] > 16: continue
            if s * (z['ext0'] - z['ext']) > 0.5 * z['A4']: continue     # the zone gave way
            if (s == 1 and c[j] > z['mss']) or (s == -1 and c[j] < z['mss']):
                rows.append((j, s, c[j], z['ext'] - s * 0.1 * AE[j], z['bits'], TB['mss'], z['nz'], AE[j], z['A4'])); continue
            keep.append(z)
        # one pending tap per side
        act = list({z['s']: z for z in keep}.values())
    if not rows: return None
    R = pd.DataFrame(rows, columns=['j', 's', 'e', 'stop', 'zb', 'tb', 'nz', 'AE', 'A4'])
    R['t'] = t[R.j.values] + E
    return R

# ---------------------------------------------------------------- outcomes on 5m bars
def outcomes(fr, cand, cost, swap_yr):
    m5 = fr[300]; h, l, c = m5.h.values, m5.l.values, m5.c.values; t5c = m5.t.values + 300
    k0 = np.searchsorted(t5c, cand.t.values)
    ok = (k0 < len(t5c)) & (t5c[np.minimum(k0, len(t5c) - 1)] == cand.t.values)
    cand = cand[ok].copy(); k0 = k0[ok]
    s, e, stop = cand.s.values, cand.e.values, cand.stop.values
    r = s * (e - stop); A = cand.AE.values
    r = np.where(r < 0.3 * A, 0.3 * A, r); stop = e - s * r
    good = (r > 0) & (r <= 3.0 * cand.A4.values)
    cand = cand[good].copy(); k0 = k0[good]; s = s[good]; e = e[good]; stop = stop[good]; r = r[good]
    rr = r + cost / 2
    cand['stop'] = stop; cand['rr'] = rr; cand['k5'] = k0
    keys = [(T, hn, be) for T in TARGETS for hn in HOLDS for be in (0, 1) if not (be and T == 1.0)]
    res = {k: np.full(len(cand), np.nan) for k in keys}; xix = {k: np.zeros(len(cand), np.int64) for k in keys}
    nzv = cand.nz.values
    for i in range(len(cand)):
        a = k0[i] + 1; W = 1440
        hh = h[a:a + W]; ll = l[a:a + W]; cc = c[a:a + W]
        if len(hh) == 0: continue
        si, ei, sti, rri = s[i], e[i], stop[i], rr[i]
        stop_hits = (ll <= sti) if si == 1 else (hh >= sti)
        sh = np.argmax(stop_hits) if stop_hits.any() else 10 ** 9
        be_lvl = ei + si * rri
        bh_mask = (hh >= be_lvl) if si == 1 else (ll <= be_lvl)
        bh = np.argmax(bh_mask) if bh_mask.any() else 10 ** 9
        bes = ei + si * cost
        be_stop_mask = (ll <= bes) if si == 1 else (hh >= bes)
        for T in TARGETS:
            if T == 'z':
                if nzv[i] is None or (isinstance(nzv[i], float) and np.isnan(nzv[i])): continue
                Rz = si * (nzv[i] - ei) / rri
                if Rz < 1.0: continue
                tg = ei + si * min(Rz, 5.0) * rri
            else:
                tg = ei + si * T * rri
            tmask = (hh >= tg) if si == 1 else (ll <= tg)
            th = np.argmax(tmask) if tmask.any() else 10 ** 9
            for hn, H in HOLDS.items():
                Hn = min(H, len(hh))
                for be in (0, 1):
                    if be and T == 1.0: continue
                    st_idx = sh
                    if be and bh < sh and bh < Hn:
                        later = be_stop_mask[bh + 1:]
                        bsi = bh + 1 + np.argmax(later) if later.any() else 10 ** 9
                        st_idx2 = bsi; stop_px = bes
                    else:
                        st_idx2 = sh; stop_px = sti
                    if th < st_idx2 and th < Hn:
                        px, xi = tg, th
                    elif st_idx2 <= th and st_idx2 < Hn:
                        px, xi = stop_px, st_idx2
                    elif len(hh) < H:
                        px, xi = None, None                       # data ends before the trade does
                    else:
                        px, xi = cc[H - 1], H - 1
                    if px is None: continue
                    days = (xi + 1) * 300 / 86400.0
                    R = (si * (px - ei) - cost - swap_yr / 100 / 365 * ei * days) / rri
                    res[(T, hn, be)][i] = R; xix[(T, hn, be)][i] = a + xi
    for k in keys:
        nm = f"{k[0]}|{k[1]}|{k[2]}"
        cand['R_' + nm] = res[k]; cand['X_' + nm] = xix[k]
    return cand

def build(sym):
    t0 = time.time()
    if is_syn(sym):
        fr, df, pt = frames_tv(sym)
        sp = SPECS.get(sym.replace('_', ' '), {}); swap = float(sym.split('_')[1]) / 10
    else:
        fr, df, pt = frames(sym); sp = {}; swap = 0.0
    cost = cost_for(sym, df, pt)
    snaps, t4c = zone_snapshots(fr)
    TF = trend_features(fr)
    allc = []
    for E in (14400, 3600, 900, 300):
        cd = candidates(fr, E, snaps, t4c, mss_only=(E == 300))
        if cd is None: continue
        cd['E'] = E
        allc.append(cd)
    cand = pd.concat(allc, ignore_index=True)
    cand = outcomes(fr, cand, cost, swap)
    d_ema, d_ms, h4_ms, h4_e = trend_at(TF, cand.t.values)
    cand['d_ema'], cand['d_ms'], cand['h4_ms'], cand['h4_e'] = d_ema, d_ms, h4_ms, h4_e
    meta = dict(sym=sym, cost=cost, vmin=float(sp.get('volume_min', 0.01)), step=float(sp.get('volume_step', 0.01)), syn=is_syn(sym),
                t0=int(fr[300].t.values[0]), t1=int(fr[300].t.values[-1]), secs=round(time.time() - t0))
    pickle.dump(dict(meta=meta, cand=cand), open(os.path.join(OUT, f'cand_{sym}.pkl'), 'wb'))
    print(sym, len(cand), meta['secs'], 's', flush=True)

if __name__ == '__main__':
    for s in sys.argv[1:]:
        if os.path.exists(os.path.join(OUT, f'cand_{s}.pkl')): continue
        build(s)
