"""Do round numbers behave differently on V90 (1s)? Break -> move away -> come back (retest) -> hold or fail.
The same events at levels shifted off the round number are the control."""
import numpy as np, pandas as pd
SP = '/tmp/claude-0/-home-claude-algoedge/97e8139e-409d-5f20-a17c-a32cee9eb36d/scratchpad'
h1 = pd.read_parquet(SP + '/v90/h1.parquet')
t, o, h, l, c = (h1[k].values for k in ('t', 'o', 'h', 'l', 'c'))
N = len(c)

def events(step, offset, away=0.02, tol=0.003, hold=0.015, fail=0.008, wait=24 * 10):
    """For each level L = k*step + offset: an upward break (close crosses above L), price then gets `away` above L,
    then comes back within `tol` of L (the retest) before `wait` hours. Outcome after the retest: 'hold' if it then
    rallies `hold` above L before closing `fail` below L, else 'fail'. Mirror for downward breaks."""
    out = []
    lv_all = np.arange(np.floor(l.min() / step) * step + offset, h.max() + step, step)
    for L in lv_all:
        i = 1
        while i < N - 1:
            up = c[i - 1] < L <= c[i]
            dn = c[i - 1] > L >= c[i]
            if not (up or dn):
                i += 1
                continue
            s = 1 if up else -1
            # 1) it moves away
            j, got = i + 1, False
            while j < min(N, i + wait):
                if s * (c[j] - L) < -fail * L:
                    break                                   # broke back before moving away: not a clean break
                if s * ((h[j] if s == 1 else l[j]) - L) >= away * L:
                    got = True
                    break
                j += 1
            if not got:
                i = j + 1
                continue
            # 2) it comes back to the level
            k, ret = j + 1, False
            while k < min(N, j + wait):
                if s * ((l[k] if s == 1 else h[k]) - L) <= tol * L:
                    ret = True
                    break
                k += 1
            if not ret:
                i = k + 1
                continue
            # 3) hold or fail
            m, res = k + 1, None
            while m < N:
                if s * (c[m] - L) <= -fail * L:
                    res = 'fail'
                    break
                if s * ((h[m] if s == 1 else l[m]) - L) >= hold * L:
                    res = 'hold'
                    break
                m += 1
            if res:
                out.append((t[k], L, s, res, m - k))
            i = max(m, k) + 1
    return pd.DataFrame(out, columns=['t', 'L', 's', 'res', 'bars'])

rows = []
for step in (1000, 2000, 2500, 5000):
    for off_frac in (0.0, 0.17, 0.33, 0.5, 0.67, 0.83):
        e = events(step, off_frac * step)
        if len(e):
            rows.append((step, off_frac, len(e), (e.res == 'hold').mean(), e.bars.median()))
r = pd.DataFrame(rows, columns=['step', 'offset', 'n', 'hold_rate', 'median_bars'])
print(r.to_string())
print()
for step in (1000, 2000, 2500, 5000):
    x = r[r.step == step]
    print(step, 'round', round(x[x.offset == 0].hold_rate.iloc[0], 3), 'n', int(x[x.offset == 0].n.iloc[0]),
          '| shifted mean', round(x[x.offset > 0].hold_rate.mean(), 3), 'n', int(x[x.offset > 0].n.sum()))
