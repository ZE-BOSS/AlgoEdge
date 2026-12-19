# server-side: pull M5 history from MT5 and run the SMC video-1 tests (exact + tuned) per period
import sys, time, numpy as np, pandas as pd
sys.path.insert(0, '/tmp/smc')
import backend  # installs the MT5 bridge
import MetaTrader5 as mt5
from core import summarize, SYMS
import v1
assert mt5.initialize()
out = {}
for s in SYMS:
    mt5.symbol_select(s, True)
    chunks = []
    t1 = int(time.time())
    for k in range(12):
        r = mt5.copy_rates_from(s, mt5.TIMEFRAME_M5, t1, 50000)
        if r is None or len(r) == 0: break
        chunks.append(pd.DataFrame(r)); t1 = int(r['time'][0]) - 1
        if len(r) < 50000: break
    df = pd.concat(chunks).drop_duplicates('time').sort_values('time').reset_index(drop=True)
    df = df[['time', 'open', 'high', 'low', 'close']]
    df = df[df.time < (int(time.time()) // 300) * 300]
    df.to_parquet(f'/tmp/smc/{s.replace(" ", "_")}.parquet')
    out[s] = df
    print(s, len(df), pd.to_datetime(df.time.iloc[0], unit='s'), pd.to_datetime(df.time.iloc[-1], unit='s'), flush=True)
CFG = {'exact': dict(need_fvg=True, sl='ltf', entry='edge', tp='ext'),
       'tuned': dict(n_htf=3, n_ltf=2, sl='htf', entry='mid', need_fvg=False, tp='r', tp_r=1.0, sl_buf=0.0)}
rows = []
for name, P in CFG.items():
    for s, df in out.items():
        tr = pd.DataFrame(v1.run(df, s, P))
        if not len(tr): continue
        tr['y'] = pd.to_datetime(tr.t_in, unit='s').dt.year
        tr['p'] = np.where(tr.t_in >= pd.Timestamp('2026-10-01').timestamp(), 'holdout', tr.y.astype(str))
        for p, g in tr.groupby('p'):
            st = summarize(g.to_dict('records'), s)
            rows.append(dict(cfg=name, sym=s[:22], period=p, n=st['n'], win=st['win'], R=st['R'], dd=st['ddR'],
                             streak=st['streak'], ld=st['loss_days'], gm=st['green_months']))
pd.set_option('display.width', 200)
print(pd.DataFrame(rows).to_string(index=False))
