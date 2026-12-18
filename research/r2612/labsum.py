import glob, os, numpy as np, pandas as pd
pd.set_option('display.width', 250); pd.set_option('display.max_columns', 40); pd.set_option('display.max_rows', 400)
G = pd.concat([pd.read_csv(f) for f in glob.glob('out/lab/grid_*.csv')], ignore_index=True)
G['fam'] = G.E.astype(str) + '|' + G.trig + '|' + G.zone + '|' + G.filt
fam = G.groupby(['sym', 'fam']).apply(lambda d: pd.Series(dict(fam_pos=(d.totR > 0).mean(), fam_both=((d.isR > 0) & (d.oosR > 0)).mean()))).reset_index()
G = G.merge(fam, on=['sym', 'fam'])
G['score'] = G.totR / G.ddR.clip(lower=1)
G.to_pickle('out/lab/all.pkl')
print(len(G))
