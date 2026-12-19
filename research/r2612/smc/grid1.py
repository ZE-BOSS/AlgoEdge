import sys, json, itertools, numpy as np, pandas as pd
from multiprocessing import Pool
from core import load_m5, resample, summarize, SYMS
import v1
M5 = {s: load_m5(s) for s in SYMS}
M15 = {s: resample(M5[s], 900) for s in SYMS}
def job(args):
    ltf, p = args
    out = []
    for s in SYMS:
        tr = v1.run(M5[s] if ltf == 5 else M15[s], s, p)
        st = summarize(tr, s); st.update(p); st['ltf'] = ltf; out.append(st)
    return out
G = []
for ltf, n_htf, n_ltf, sl, tp, entry, kinds, fvg in itertools.product(
        [5, 15], [3, 5], [2, 3, 5], ['ltf', 'htf'], ['ext', 1.0, 2.0], ['edge', 'mid'], ['all', 'bos'], [True, False]):
    p = dict(n_htf=n_htf, n_ltf=n_ltf, sl=sl, entry=entry, need_fvg=fvg,
             kinds=('BOS', 'CHOCH') if kinds == 'all' else ('BOS',))
    if tp == 'ext': p['tp'] = 'ext'
    else: p.update(tp='r', tp_r=tp)
    G.append((ltf, p))
with Pool(2) as pool:
    res = [r for rr in pool.map(job, G) for r in rr]
df = pd.DataFrame(res); df['kinds'] = df.kinds.astype(str)
df.to_pickle('/tmp/claude-0/-home-claude-algoedge/97e8139e-409d-5f20-a17c-a32cee9eb36d/scratchpad/grid1.pkl')
keys = ['ltf','n_htf','n_ltf','sl','tp','tp_r','entry','kinds','need_fvg']
agg = df.groupby(keys).agg(R=('R','sum'), n=('n','sum'), win=('win','mean'), minR=('R','min'), dd=('ddR','max')).reset_index()
pd.set_option('display.width', 250)
print(agg.sort_values('R', ascending=False).head(25).to_string())
print(agg.sort_values('win', ascending=False).head(10).to_string())
print('positive combos', (agg.R>0).sum(), 'of', len(agg), ' all-4-positive', (agg.minR>0).sum())
