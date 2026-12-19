import sys, time, json
import pandas as pd
from core import load_m5, summarize, SYMS
import v2
pd.set_option('display.width', 250); pd.set_option('display.max_columns', 30)
P = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
rows = []
for s in SYMS:
    m5 = load_m5(s)
    t0 = time.time(); tr = v2.run(m5, s, P)
    st = summarize(tr, s); st['sec'] = round(time.time() - t0, 1)
    if tr: st['why'] = pd.DataFrame(tr).why.value_counts().to_dict()
    rows.append(st)
print(pd.DataFrame(rows).drop(columns=['months'], errors='ignore').to_string())
