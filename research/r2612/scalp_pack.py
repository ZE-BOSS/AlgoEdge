"""Pack the server's scalper study results compactly for transfer: prints base64(gzip(json)) in 180-char lines,
page by page (python scalp_pack.py PAGE, 30 lines a page; PAGE 0 prints the number of pages).
v2: integers only, identical runs stored once, series only for the headline run."""
import os, sys, json, glob, gzip, base64, datetime as dt
D = os.environ.get('SCALP_OUT', '/opt/algoedge/research_out/scalp_syn')
NUM = ['lot', 'n', 'win', 'net', 'blown', 'dd', 'wd', 'ww', 'wm', 'ld', 'lw', 'lm', 'nd', 'nw', 'nm', 'h1', 'h2', 'bd', 'pf', 'max_open']
DATES = ['first_blow', 'wd_d', 'ww_d', 'wm_d']

def doy(s):
    if not s: return -1
    if len(s) == 7: return int(s[5:7])                     # month 'YYYY-MM' -> month number
    return dt.date.fromisoformat(s).timetuple().tm_yday

def enc(v):
    e = []
    for k in NUM:
        x = v.get(k)
        e.append(None if x is None else (round(x, 3) if k in ('lot', 'pf') else int(round(x))))
    return e + [doy(v.get(k)) for k in DATES]

out = {}
for f in sorted(glob.glob(os.path.join(D, '*.json'))):
    r = json.load(open(f))
    s1 = r['s1']
    def row(st):
        for x in s1:
            if [round(a, 4) for a in x[:5]] == [round(a, 4) for a in st]:
                return [int(x[5]), int(round(x[6])), int(round(x[7])), int(round(x[8])), int(x[9]), int(round(x[10])), round(x[11], 1)]
        return None
    runs, seen = {}, {}
    for k, v in r['runs'].items():
        e = enc(v); sig = json.dumps(e)
        runs[k] = seen.get(sig, e)
        if isinstance(runs[k], list): seen.setdefault(sig, k)
    b = r['runs'].get('best|500|low', {}); d = r['runs'].get('default|500|low', {})
    out[r['sym']] = dict(m=[round(r['A1'], 6), round(r['spread'], 6), r['ticks'], r.get('vmin'), int(r['best_ok']),
                            sum(1 for x in s1 if x[7] > 0 and x[8] > 0 and x[9] == 0), len(s1)],
                         s=r['sets'], b1=row(r['sets']['best']), d1=row(r['sets']['default']), r=runs,
                         wk=[int(round(x)) for x in b.get('wk') or []], eq=[int(round(x)) for x in b.get('eqw') or []],
                         mo=[int(round(x)) for x in b.get('mo') or []], dmo=[int(round(x)) for x in d.get('mo') or []],
                         dwk=[int(round(x)) for x in d.get('wk') or []],
                         s1=[[x[0], int(x[1]), int(x[2]), int(x[3]), int(x[4]), int(x[5]), int(round(x[6])), int(round(x[7])), int(round(x[8])), int(x[9]), int(round(x[10]))] for x in s1])
b = base64.b64encode(gzip.compress(json.dumps(out, separators=(',', ':')).encode(), 9)).decode()
lines = [b[i:i + 180] for i in range(0, len(b), 180)]
pages = (len(lines) + 29) // 30
p = int(sys.argv[1]) if len(sys.argv) > 1 else 0
if p == 0:
    print('PAGES', pages, 'CHARS', len(b), 'SYMS', len(out))
else:
    print('\n'.join(lines[(p - 1) * 30: p * 30]))
    print('END_PAGE', p)
