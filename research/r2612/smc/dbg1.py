import sys, json, numpy as np, pandas as pd
from core import load_m5, SYMS
import v1
s = SYMS[int(sys.argv[1])]; P = json.loads(sys.argv[2]) if len(sys.argv)>2 else {}
m5 = load_m5(s); tr = pd.DataFrame(v1.run(m5, s, P))
tr['tin']=pd.to_datetime(tr.t_in,unit='s'); tr['hold_h']=(tr.t_out-tr.t_in)/3600
print(tr[tr.why=='tp'].r.describe())
print(tr.groupby(pd.qcut(tr.r.where(tr.why=='tp'), 4, duplicates='drop')).size())
print(tr.head(15)[['tin','d','kind','r','risk','why','hold_h']])
print('median risk', tr.risk.median(), 'price', m5.close.iloc[-1], 'median hold', tr.hold_h.median())
