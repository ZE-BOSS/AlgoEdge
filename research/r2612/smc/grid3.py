import sys, itertools, pandas as pd
from multiprocessing import Pool
from core import load_m5, summarize, SYMS
import v2
M5 = {s: load_m5(s) for s in SYMS}
def job(p):
    out = []
    for s in SYMS:
        tr = v2.run(M5[s], s, p)
        st = summarize(tr, s); st.update(p)
        if tr:
            d = pd.DataFrame(tr); cut = pd.Timestamp('2026-06-01').timestamp()
            st['tr'] = d.r[d.t_in < cut].sum(); st['te'] = d.r[d.t_in >= cut].sum()
        out.append(st)
    return out
G = []
for mode, htf in [('sweep', 900), ('sweep', 1800), ('sweep', 3600), ('confirm', 300), ('confirm', 900), ('tap', 300), ('tap', 900), ('tap', 3600)]:
    for nh, nl, tp, untested, needz in itertools.product([2, 3, 5], [2, 3], ['ext', 0.75, 1.0, 1.5], [True, False], [True, False]):
        p = dict(mode=mode, htf=htf, n_htf=nh, n_ltf=nl, untested=untested, need_zone=needz)
        if tp == 'ext': p['tp'] = 'ext'
        else: p.update(tp='r', tp_r=tp)
        if mode == 'tap' and nl != 2: continue
        G.append(p)
print(len(G))
with Pool(2) as pool:
    res = [r for rr in pool.map(job, G) for r in rr]
pd.DataFrame(res).to_pickle(sys.argv[1])
