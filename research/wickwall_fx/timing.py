import sys, time; sys.path.insert(0, '.'); sys.path.insert(0, 'research/wickwall_fx')
from data import frames
from backend.wickwall import strategy as S, core as C
fr, df, pt = frames('GBPJPY', '2025-09-01', '2025-12-01')
print(len(fr[300]), pt, df.sp.median())
for m in ('pdw', 'clu4', 'piv1', 'piv4'):
    t0 = time.time(); ev = C.gen_events(None, fr, [], extra=S.zone_set(fr, m)); print(m, len(ev), round(time.time()-t0, 1), 's')
