import json,sys
d=json.load(open('/opt/algoedge/research/r2026/out/nfp.json'))
def c(cfg): return "N%s st%s d%s tp%s sl%s %s h%s L%s"%(cfg['N'],cfg['step'],cfg['d0'],cfg['tp'],cfg['sl'],'OCO' if cfg['oco'] else 'both',cfg['hold'],cfg.get('lead'))
def s(x): return "fills %s wr %s net %s pf %s dd %s worst %s best %s avgW %s avgL %s worstTr %s up %s/%s maxopen %s"%(x['fills'],x['wr'],x['net'],x['pf'],x['maxdd'],x['worst_event'],x['best_event'],x['avg_win'],x['avg_loss'],x['worst_trade'],x['events_up'],x['events'],x['max_open'])
sec=sys.argv[1]
if sec=='ev':
    for e in d['events']:
        m=e.get('move_gc') or {}; sp=e.get('deriv_spread') or {}
        print(e['date'],'up',m.get('up'),'dn',m.get('down'),'whip',m.get('whipsaw'),m.get('first'),'| spr',sp.get('normal_median'),sp.get('release_min_median'),sp.get('release_min_max'),sp.get('next_4min_median'))
if sec=='named':
    for k,v in d['named'].items(): print(k[:20],'|',c(v['cfg']),'|',s(v),'| ev',v['per_event'])
    print('share_positive',d['share_positive'])
if sec=='top':
    for v in d['top'][:12]: print(c(v['cfg']),'|',s(v))
if sec=='byn':
    for n,v in d['by_n'].items(): print(n,c(v['cfg']),'|',s(v),'| ev',v['per_event'])
if sec=='worst':
    for v in d['worst']: print(c(v['cfg']),'|',s(v))
if sec=='stress':
    for r in d['stress']:
        print(c(r['cfg']),'|',' ; '.join("%s: net %s pf %s dd %s"%(k,r[k]['net'],r[k]['pf'],r[k]['maxdd']) for k in r if k!='cfg'))
if sec=='ticks':
    for r in d['on_ticks']:
        print(c(r['cfg']),'|',r['dates'][0],'..',r['dates'][-1],'| ticks net',r['ticks']['net'],'pf',r['ticks']['pf'],'wr',r['ticks']['wr'],r['ticks']['per_event'],'| gc',r['gc_same_days']['net'],r['gc_same_days']['per_event'])
