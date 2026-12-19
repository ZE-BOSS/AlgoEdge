import sys, pandas as pd, numpy as np
df = pd.read_pickle(sys.argv[1]); df = df[df.n > 0]
keys = [k for k in sys.argv[2].split(',')]
a = df.groupby(keys).agg(R=('R','sum'), tr=('tr','sum'), te=('te','sum'), n=('n','sum'), win=('win','mean'),
                         minR=('R','min'), dd=('ddR','max'), streak=('streak','max'), ld=('loss_days','mean')).reset_index()
pd.set_option('display.width', 250); pd.set_option('display.max_columns', 30)
print('corr tr/te', np.corrcoef(a.tr, a.te)[0,1].round(2), ' n combos', len(a), ' all>0', ((a.minR>0)).sum(), ' tr>0&te>0', ((a.tr>0)&(a.te>0)).sum())
print(a.sort_values('tr', ascending=False).head(int(sys.argv[3]) if len(sys.argv)>3 else 20).to_string())
