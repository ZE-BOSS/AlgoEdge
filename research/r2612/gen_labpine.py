"""Write tradingview/lab_4h_combos_test.pine: the 4H component combinations picked in Python, run side by side on
TradingView's own history (a research helper; results go to the Pine Logs)."""
import pandas as pd
P = pd.read_pickle('out/lab/picks.pkl')
p = P[(P.sym.str.startswith('Vol')) & (P.E == 14400) & (P.zone != 'dbos') & (P.trig != 'mss')]
top = p.groupby('sym').head(3)
combos = [tuple(x) for x in top[['trig', 'zone', 'filt', 'exit']].drop_duplicates().values]
combos += [('rej', 'sw4', 'h4_ms', '1.0|week|0'), ('rej', 'sw4', 'd_ms', '1.0|day|0'), ('wick', 'sw4', 'td', '2.0|week|0'),
           ('rej', 'sw4', 'td2', '1.5|week|0'), ('ql', 'sw4', 'h4_ms', '3.0|week|1'), ('ql', 'sw4', 'td', '2.0|week|0')]
TR = dict(touch=0, wick=1, pin=2, engulf=3, star=4, dbl=5, rej=6, ql=7)
ZN = dict(sw4=1, pdw=2, obf=4, any=7)
FL = dict(none=0, d_ema=1, d_ms=2, h4_ms=3, h4_e=4, td=5, td2=6)
rows = []
for tr, zn, fl, ex in combos:
    tp, hold, be = ex.split('|'); tpv = -1.0 if tp == 'z' else float(tp)
    rows.append((TR[tr], ZN[zn], FL[fl], tpv, 6 if hold == 'day' else 30, int(be), f'{tr} {zn} {fl} {ex}'))
pd.DataFrame(rows, columns=['trig', 'zone', 'filt', 'tp', 'hold', 'be', 'name']).to_csv('out/lab/pine_combos.csv')
N = len(rows)
arr = lambda k, f=str: 'array.from(' + ', '.join(f(r[k]) for r in rows) + ')'
src = open('../../tradingview/_lab_template.pine').read()
src = src.replace('__N__', str(N)).replace('__TRIG__', arr(0)).replace('__ZONE__', arr(1)).replace('__FILT__', arr(2)) \
    .replace('__TP__', arr(3, lambda v: repr(float(v)))).replace('__HOLD__', arr(4)).replace('__BE__', arr(5))
open('../../tradingview/lab_4h_combos_test.pine', 'w').write(src)
print(N, len(src))
