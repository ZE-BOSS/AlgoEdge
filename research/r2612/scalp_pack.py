"""Pack the server's scalper study results compactly for transfer: prints base64(gzip(json)) in 180-char lines,
page by page (python scalp_pack.py PAGE, 30 lines a page; PAGE 0 prints the number of pages)."""
import os, sys, json, glob, gzip, base64
D = '/opt/algoedge/research_out/scalp_syn'
KEYS = ['lot', 'n', 'win', 'net', 'blown', 'dd', 'pf', 'max_open', 'wd', 'ww', 'wm', 'ld', 'lw', 'lm', 'nd', 'nw', 'nm', 'h1', 'h2', 'bd']
DATES = ['first_blow', 'wd_d', 'ww_d', 'wm_d']
out = {}
for f in sorted(glob.glob(os.path.join(D, '*.json'))):
    r = json.load(open(f))
    s1 = r['s1']
    s1s = sorted(s1, key=lambda x: (x[7] > 0 and x[8] > 0 and x[9] == 0, x[6] / max(x[10], 1e-9)), reverse=True)
    runs = {}
    for k, v in r['runs'].items():
        e = [v.get(x) for x in KEYS] + [v.get(x) for x in DATES]
        if k.startswith('best') and k.endswith('medium') or k.startswith('default|500|medium') or k.startswith('best|500|low'):
            e += [v.get('wk'), v.get('mo'), v.get('eqw')]
        runs[k] = e
    out[r['sym']] = dict(A1=round(r['A1'], 6), spr=round(r['spread'], 6), ticks=r['ticks'], kept=r['kept'], vmin=r.get('vmin'), pv1=r.get('pv1'), ok=r['best_ok'], sets=r['sets'],
                         top=s1s[:8], dflt=[x for x in s1 if x[0] == 1.0 and x[1] == 4 and x[2] == 20 and x[3] == 0 and x[4] == 0],
                         npos=sum(1 for x in s1 if x[7] > 0 and x[8] > 0 and x[9] == 0), nall=len(s1),
                         byk={str(k): round(sum(x[6] for x in s1 if x[0] == k) / max(1, sum(1 for x in s1 if x[0] == k)), 1) for k in sorted({x[0] for x in s1})},
                         runs=runs)
b = base64.b64encode(gzip.compress(json.dumps(out, separators=(',', ':')).encode(), 9)).decode()
lines = [b[i:i + 180] for i in range(0, len(b), 180)]
pages = (len(lines) + 29) // 30
p = int(sys.argv[1]) if len(sys.argv) > 1 else 0
if p == 0:
    print('PAGES', pages, 'CHARS', len(b), 'SYMS', len(out))
else:
    print('\n'.join(lines[(p - 1) * 30: p * 30]))
    print('END_PAGE', p)
