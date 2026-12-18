"""Pick, per volatility index, the tested configuration that made money in BOTH Jan-Jun and Jul-Oct 2026, with enough
trades (>= 30), best net profit per unit of drawdown; also a 'high win rate' pick (win >= 55%)."""
import pandas as pd, numpy as np, json, pickle, os
from common import SPECS
d = pd.read_csv('out/syn_Volatility_100_(1s)_Index_20.csv').fillna({'be': 'none', 'trend': 'none'})
d['v'] = d.sym.str.extract(r'Volatility_(\d+)').astype(int)
d['ok'] = (d.h1 > 0) & (d.h2 > 0) & (d.n >= 30)
d['score'] = d.net / d.dd_pct.clip(lower=3)
d = d[d.dd_pct < 60]                              # a $1,000 account must survive the minimum lot
picks = []
for sym, g in d.groupby('sym'):
    ok = g[g.ok]
    best = ok.sort_values('score', ascending=False).head(1)
    hw = ok[ok.win >= 0.55].sort_values('score', ascending=False).head(1)
    for kind, row in (('best', best), ('high win', hw)):
        if len(row):
            r = row.iloc[0].to_dict(); r['kind'] = kind; picks.append(r)
    if not len(best):
        r = g.sort_values('net', ascending=False).iloc[0].to_dict(); r['kind'] = 'none passed'; picks.append(r)
P = pd.DataFrame(picks)
# lot size for $20 risk vs broker minimum
lots = []
for _, r in P.iterrows():
    tr = pickle.load(open(f"out/syn_{r.sym}.pkl", 'rb'))
    key = f"{r.strat}|tp={r.tp}|{r.hold}|be={None if r.be == 'none' else float(r.be)}|trend={None if r.trend == 'none' else r.trend}"
    tl = tr.get(key) or []
    rp = np.median([x['risk_price'] for x in tl]) if tl else np.nan
    spec = SPECS.get(r.sym.replace('_', ' '), {})
    lots.append((round(20 / rp, 3) if rp == rp else None, spec.get('volume_min'), round(rp, 4) if rp == rp else None, key))
P['lots_for_20'] = [x[0] for x in lots]; P['min_lot'] = [x[1] for x in lots]; P['stop_dist'] = [x[2] for x in lots]; P['key'] = [x[3] for x in lots]
P.to_csv('out/syn_picks.csv', index=False)
pd.set_option('display.width', 260); pd.set_option('display.max_rows', 100)
print(P[['sym', 'kind', 'strat', 'tp', 'hold', 'be', 'trend', 'n', 'per_week', 'win', 'net', 'ret_pct', 'dd_pct', 'pf', 'worst_run', 'h1', 'h2', 'avg_risk_usd', 'avg_lots', 'min_lot']].to_string(index=False))
