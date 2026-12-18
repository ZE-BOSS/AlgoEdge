"""Download Deriv synthetic-index ticks (Jan 1 2026 -> now) from Deriv's public API, one UTC day per file:
data/deriv_ticks/<symbol>/<YYYYMMDD>.npz with t (epoch s) and quote. Needs network access to ws.derivws.com.

    python research/r2612/deriv_ticks.py                 # every Volatility, Crash, Boom, Step and Jump index
    python research/r2612/deriv_ticks.py 1HZ90V R_75     # only these (Deriv API codes)
"""
import asyncio, json, os, sys, time
from datetime import datetime, timedelta, timezone
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT = os.path.join(ROOT, 'data', 'deriv_ticks')
URL = 'wss://ws.derivws.com/websockets/v3?app_id=1089'
START = datetime(2026, 1, 1, tzinfo=timezone.utc)
FAMILIES = ('Volatility', 'Crash', 'Boom', 'Step', 'Jump')

async def call(ws, req):
    await ws.send(json.dumps(req))
    while True:
        m = json.loads(await ws.recv())
        if m.get('echo_req', {}).get('req_id') == req.get('req_id'):
            return m

async def day(ws, sym, d, rid):
    a, b = int(d.timestamp()), int((d + timedelta(days=1)).timestamp()) - 1
    ts, qs = [], []
    cur = a
    while cur <= b:
        m = await call(ws, {'ticks_history': sym, 'start': cur, 'end': b, 'style': 'ticks', 'count': 5000, 'req_id': rid})
        if 'error' in m:
            raise RuntimeError(m['error'].get('message'))
        h = m.get('history') or {}
        t, p = h.get('times') or [], h.get('prices') or []
        if not t:
            break
        ts += t; qs += p
        if len(t) < 5000:
            break
        cur = int(t[-1]) + 1
    return np.array(ts, np.int64), np.array(qs, np.float64)

async def main(codes):
    import websockets
    async with websockets.connect(URL, max_size=2 ** 24) as ws:
        act = await call(ws, {'active_symbols': 'brief', 'req_id': 1})
        syn = {s['symbol']: s['display_name'] for s in act['active_symbols'] if s.get('market') == 'synthetic_index'
               and any(f in s['display_name'] for f in FAMILIES)}
        want = codes or sorted(syn)
        print(len(want), 'symbols', flush=True)
        today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        rid = 2
        for sym in want:
            od = os.path.join(OUT, sym); os.makedirs(od, exist_ok=True)
            json.dump({'code': sym, 'name': syn.get(sym, sym)}, open(os.path.join(od, 'meta.json'), 'w'))
            d = START; t0 = time.time(); n = 0
            while d < today:
                f = os.path.join(od, f'{d:%Y%m%d}.npz')
                if not os.path.exists(f):
                    rid += 1
                    t, q = await day(ws, sym, d, rid)
                    np.savez_compressed(f, t=t, quote=q); n += len(t)
                d += timedelta(days=1)
            print(sym, syn.get(sym), n, 'ticks', round(time.time() - t0), 's', flush=True)

if __name__ == '__main__':
    asyncio.run(main(sys.argv[1:]))
