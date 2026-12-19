import sys, json, itertools, numpy as np, pandas as pd
from multiprocessing import Pool
from core import load_m5, resample, summarize, SYMS
import v1
M5 = {s: load_m5(s) for s in SYMS}
def job(p):
    out = []
    for s in SYMS:
        tr = v1.run(M5[s], s, p)
        st = summarize(tr, s); st.update(p)
        if tr:
            d = pd.DataFrame(tr); cut = pd.Timestamp('2026-06-01').timestamp()
            st['tr'] = d.r[d.t_in < cut].sum(); st['te'] = d.r[d.t_in >= cut].sum()
        out.append(st)
    return out
base = dict(n_htf=3, n_ltf=2, sl='htf', entry='mid', need_fvg=False, tp='r', tp_r=1.0)
G = []
for htf, tpr, be, buf, watch, lim, nh in itertools.product([1800, 3600, 7200, 14400], [0.75, 1.0, 1.25, 1.5], [0, 0.5],
                                                  [0.0, 0.25], [12, 24, 48], [6, 24], [2, 3]):
    G.append({**base, 'htf': htf, 'tp_r': tpr, 'be_r': be, 'sl_buf': buf, 'watch_h': watch, 'limit_h': lim, 'n_htf': nh})
with Pool(2) as pool:
    res = [r for rr in pool.map(job, G) for r in rr]
df = pd.DataFrame(res)
df.to_pickle(sys.argv[1])
