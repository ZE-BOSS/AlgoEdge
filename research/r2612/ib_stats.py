"""Morad Askar's statistics (initial balance and overnight range), checked on Deriv CFD data, and a simple IB-break
trade. RTH = 09:30-16:00 New York; IB = 09:30-10:30; overnight = previous 16:00 to 09:30."""
import sys, os, json, numpy as np, pandas as pd
from common import load_m5, cost_for, stats
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'out')

def run(sym):
    df, pt = load_m5(sym); cost = cost_for(sym, df, pt)
    ts = pd.to_datetime(df.t, unit='s', utc=True).dt.tz_convert('America/New_York')
    df = df.assign(d=ts.dt.date, hm=ts.dt.hour * 100 + ts.dt.minute)
    days = sorted(df.d.unique()); res = []; trades = {k: [] for k in ('all', 'inside_prev_ib', 'outside_prev_ib')}
    prev = None
    g = dict(tuple(df.groupby('d')))
    for k, d in enumerate(days):
        x = g[d]
        rth = x[(x.hm >= 930) & (x.hm < 1600)]
        if len(rth) < 70: prev = None; continue
        ib = rth[rth.hm < 1030]; after = rth[rth.hm >= 1030]
        if len(ib) < 11 or len(after) < 50: prev = None; continue
        ibh, ibl = ib.h.max(), ib.l.min(); op = rth.o.iloc[0]
        # overnight: previous day 16:00 -> today 09:30
        if k > 0 and days[k - 1] in g:
            y = g[days[k - 1]]; on = pd.concat([y[y.hm >= 1600], x[x.hm < 930]])
        else:
            on = x[x.hm < 930]
        r = dict(day=str(d), ib_hi_taken=bool(after.h.max() > ibh), ib_lo_taken=bool(after.l.min() < ibl))
        if len(on) > 20:
            onh, onl = on.h.max(), on.l.min()
            r['open_inside_on'] = bool(onl < op < onh)
            r['on_touched'] = bool(rth.h.max() >= onh or rth.l.min() <= onl)
        if prev is not None:
            r['open_inside_prev_ib'] = bool(prev[1] < op < prev[0])
        res.append(r)
        # trade: first 5m close beyond the IB after 10:30, stop at IB middle, target IB edge + 1 x IB range, out at 16:00
        rng = ibh - ibl; mid = (ibh + ibl) / 2
        a = after.reset_index(drop=True)
        for i in range(len(a)):
            s = 1 if a.c[i] > ibh else (-1 if a.c[i] < ibl else 0)
            if not s: continue
            e = a.c[i]; stop = mid; tgt = (ibh + rng) if s == 1 else (ibl - rng); rr = s * (e - stop) + cost / 2
            R = None
            for j in range(i + 1, len(a)):
                if (a.l[j] <= stop) if s == 1 else (a.h[j] >= stop): R = (s * (stop - e) - cost) / rr; break
                if (a.h[j] >= tgt) if s == 1 else (a.l[j] <= tgt): R = (s * (tgt - e) - cost) / rr; break
            if R is None: R = (s * (a.c.iloc[-1] - e) - cost) / rr
            tag = 'inside_prev_ib' if r.get('open_inside_prev_ib') else 'outside_prev_ib'
            trades['all'].append(R); trades[tag].append(R)
            break
        prev = (ibh, ibl)
    R = pd.DataFrame(res)
    out = dict(sym=sym, days=len(R), p_ib_one_side=float((R.ib_hi_taken | R.ib_lo_taken).mean()), p_ib_both=float((R.ib_hi_taken & R.ib_lo_taken).mean()),
               p_ib_one_side_open_inside_prev=float((R[R.open_inside_prev_ib == True].ib_hi_taken | R[R.open_inside_prev_ib == True].ib_lo_taken).mean()) if 'open_inside_prev_ib' in R else None,
               p_on_touched=float(R.on_touched.dropna().mean()), p_on_touched_open_inside=float(R[R.open_inside_on == True].on_touched.mean()),
               trade={k: stats(v) for k, v in trades.items()})
    return out

if __name__ == '__main__':
    res = [run(s) for s in sys.argv[1:]]
    json.dump(res, open(os.path.join(OUT, 'ib_stats.json'), 'w'), indent=1, default=str)
    for r in res: print(json.dumps(r, default=str))
