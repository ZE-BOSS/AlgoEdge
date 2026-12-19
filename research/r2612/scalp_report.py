"""Scalping Bot on the synthetic indices - the PDF (research/r2612/out/scalp/packed.json -> PDF)."""
import os, sys, json, base64, io
import numpy as np, pandas as pd
import matplotlib; matplotlib.use('Agg')
import matplotlib.pyplot as plt
HERE = os.path.dirname(os.path.abspath(__file__))
import datetime as dt
NUM = ['lot', 'n', 'win', 'net', 'blown', 'dd', 'wd', 'ww', 'wm', 'ld', 'lw', 'lm', 'nd', 'nw', 'nm', 'h1', 'h2', 'bd', 'pf', 'max_open']
DATES = ['first_blow', 'wd_d', 'ww_d', 'wm_d']
BALS = [200, 500, 700, 1000]; RISKS = ['low', 'medium', 'high', 'very high']
RISK_MULT = {'low': 1, 'medium': 2, 'high': 5, 'very high': 10}
WEEKS = pd.date_range('2026-01-04', '2026-12-20', freq='W-SUN')
MONTHS = pd.date_range('2026-01-01', '2026-12-01', freq='MS')

def _date(k, v):
    if v is None or v < 0: return None
    if k == 'wm_d': return dt.date(2026, v, 1).strftime('%B')
    return (dt.date(2026, 1, 1) + dt.timedelta(days=v - 1)).strftime('%d %b')

def _load():
    raw = json.load(open(os.path.join(HERE, 'out', 'scalp', 'packed.json')))
    P = {}
    for sym, x in raw.items():
        runs = {}
        for k, e in x['r'].items():
            if isinstance(e, str): e = x['r'][e]
            d = dict(zip(NUM, e[:len(NUM)])); d.update({kk: _date(kk, vv) for kk, vv in zip(DATES, e[len(NUM):])})
            runs[k] = d
        b = runs.get('best|500|low'); dd = runs.get('default|500|low')
        if b: b.update(wk=x['wk'], eqw=x['eq'], mo=x['mo'])
        if dd: dd.update(mo=x['dmo'], wk=x.get('dwk'))
        A1, spr, ticks, vmin, ok, npos, nall = x['m']
        P[sym] = dict(A1=A1, spr=spr, ticks=ticks, vmin=vmin, ok=bool(ok), npos=npos, nall=nall, sets=x['s'], b1=x['b1'], d1=x['d1'], runs=runs, s1=x.get('s1', []))
    return P
P = _load()

def R(sym, key):
    return P[sym]['runs'].get(key)

def fam(sym):
    for f in ('Volatility', 'Crash', 'Boom', 'Jump', 'Multi Step', 'Step'):
        if sym.startswith(f): return f if f != 'Multi Step' else 'Step'
    return 'Other'

def short(sym):
    return sym.replace(' Index', '').replace('Volatility', 'V').replace('Multi Step', 'Multi Step').replace('Step Index', 'Step')

def setting_txt(s, A1):
    k, m, lv, both, rs = s
    return (f"grid every {k:g} x the 1-min range ({k * A1:.4g}), stop and trail {m} steps ({m * k * A1:.4g}), {int(lv)} levels a side, "
            f"{'both sides move together' if both else 'reopen the side taken out'}{', unfilled grid re-laid daily' if rs else ''}")

def money(x, d=0):
    if x is None: return '-'
    s = f"{abs(x):,.{d}f}"
    return ('-$' if x < 0 else '+$' if x > 0 else '$') + s

def cls(x): return 'pos' if (x or 0) > 0 else 'neg' if (x or 0) < 0 else ''

def img(fig):
    b = io.BytesIO(); fig.savefig(b, format='png', dpi=170, bbox_inches='tight'); plt.close(fig)
    return '<img src="data:image/png;base64,' + base64.b64encode(b.getvalue()).decode() + '" style="width:100%"/>'

def chart(sym, which='best'):
    r = R(sym, f'{which}|500|low')
    if not r or not r.get('wk'): return ''
    wk = r['wk']; eq = r.get('eqw') or []
    fig, ax = plt.subplots(figsize=(7.4, 1.45))
    x = np.arange(len(wk))
    ax.bar(x, wk, color=['#008a17' if v >= 0 else '#ec4647' for v in wk], width=0.8)
    ax.axhline(0, color='#888', lw=0.6)
    ax.set_xticks(x[::4], [d.strftime('%d %b') for d in WEEKS[:len(wk)][::4]], fontsize=7)
    ax.tick_params(axis='y', labelsize=7); ax.set_ylabel('$ per week', fontsize=7.5)
    ax.spines[['top', 'right']].set_visible(False); ax.grid(axis='y', color='#eee')
    if eq:
        a2 = ax.twinx(); a2.plot(x[:len(eq)], eq, color='#257de0', lw=1.3); a2.tick_params(axis='y', labelsize=7, colors='#257de0')
        a2.set_ylabel('account $ (blown = back to $500)', fontsize=7, color='#257de0'); a2.spines[['top']].set_visible(False)
    ax.set_title(f'{short(sym)} · best setting · $500 account at the minimum lot: weekly result (bars) and balance (line)', fontsize=8.5, loc='left')
    return img(fig)

CSS = """
@page { size: A4; margin: 13mm 13mm 13mm 13mm; } @page :first { margin: 0; }
body { font-family: 'Inter', Arial, sans-serif; font-size: 9pt; color: #1d2433; margin: 0; line-height: 1.4; }
.page { page-break-after: always; } .page:last-child { page-break-after: auto; }
h1 { font-size: 20pt; margin: 0 0 3mm; } h2 { font-size: 13.5pt; margin: 0 0 2mm; } h3 { font-size: 10pt; margin: 2mm 0 0.8mm; }
.cover { box-sizing: border-box; height: 296mm; overflow: hidden; background: linear-gradient(160deg,#0b1424,#1b3357); color: #e8edf5; padding: 28mm 20mm; }
.cover h1 { color: #fff; font-size: 30pt; margin-top: 30mm; } .cover .sub { font-size: 12pt; color: #b8c4d6; max-width: 150mm; }
.brand { color: #d4a74a; font-weight: 800; letter-spacing: 3px; font-size: 9pt; }
table { width: 100%; border-collapse: collapse; font-size: 8pt; margin: 1mm 0 2.5mm; }
th { text-align: left; background: #f3f6fa; color: #475467; padding: 1.1mm 1.3mm; border-bottom: 1.3px solid #cfd6e1; }
td { padding: 1mm 1.3mm; border-bottom: 1px solid #edf0f4; } td.n, th.n { text-align: right; font-variant-numeric: tabular-nums; }
.pos { color: #0b7a29; font-weight: 600; } .neg { color: #b42318; font-weight: 600; } .muted { color: #667085; } .small { font-size: 7.8pt; }
.box { background: #f6f8fb; border-left: 3px solid #257de0; padding: 2.5mm 3.5mm; margin: 2mm 0; border-radius: 2mm; }
.warn { border-left-color: #e0a100; background: #fff8e8; } .bad { border-left-color: #d64545; background: #fdeeee; } .good { border-left-color: #1f9d43; background: #eaf7ee; }
.hdr { display: flex; justify-content: space-between; border-bottom: 2px solid #13233d; margin-bottom: 2.5mm; padding-bottom: 1mm; }
.hdr span { color: #b7791f; font-weight: 800; font-size: 7.5pt; letter-spacing: 1px; text-transform: uppercase; }
.grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 3mm; }
"""

HL = 'low'      # headline tier: the minimum lot
SUMMARY_TXT = ''
FEEDBACK = ''
if os.path.exists(os.path.join(HERE, 'scalp_feedback.html')):
    FEEDBACK = open(os.path.join(HERE, 'scalp_feedback.html')).read()

def verdict(sym):
    """good = works on $500 at the minimum lot, several settings work, and the June pick still made money afterwards."""
    p = P[sym]; lo = R(sym, 'best|500|low'); o = oos(sym)
    if not p['ok']:
        return 'bad', 'No setting made money in both halves of 2026 without blowing $1,000 at the minimum lot.'
    on500 = lo and lo['blown'] == 0 and lo['h1'] > 0 and lo['h2'] > 0
    frag = p['npos'] <= 3
    held = o is not None and o['h2'] > 0
    nz, alt, rs, nw = idle(sym)
    sits = nz >= 20 and alt is not None and not rs and alt[6] <= 0
    if on500 and not frag and held and not sits:
        return 'good', 'Worked on $500 at the minimum lot in both halves of the year, several settings work, and the setting picked in June kept making money.'
    why = []
    if not on500: why.append('$500 at the minimum lot blew or lost a half-year')
    if frag: why.append(f'only {p["npos"]} of {p["nall"]} settings worked, so it is fragile')
    if not held: why.append('the setting that looked best in June lost money afterwards')
    if sits: why.append(f'it sat idle {nz} of {nw} weeks with its grid left behind the price; made to keep trading (grid re-laid daily) it lost ${abs(alt[6]):,.0f}')
    return 'warn', 'Made money in both halves on $1,000 at the minimum lot with its best setting, but ' + '; '.join(why) + '.'

def idle(sym):
    """Weeks with no result for the best setting ($500, minimum lot), and the same setting with the other re-lay choice (from the $1,000 grid)."""
    p = P[sym]; lo = R(sym, 'best|500|low'); wk = (lo or {}).get('wk') or []
    k, m, lv, b, rs = p['sets']['best']
    alt = [x for x in p['s1'] if x[0] == k and x[1] == m and x[2] == lv and x[3] == int(b) and x[4] != rs]
    return sum(1 for x in wk if x == 0), (alt[0] if alt else None), rs, len(wk)

def oos(sym):
    """Pick the setting with the best January-June result (minimum lot, $1,000), then see what it did July-December."""
    s1 = P[sym]['s1']
    if not s1: return None
    r = max(s1, key=lambda x: x[7])
    return dict(set=r[:5], h1=r[7], h2=r[8], blown=r[9])

def oos_txt(sym):
    o = oos(sym)
    if not o: return ''
    st = o['set']
    return (f"Fairness check: the setting with the best January-June ({st[0]:g}x, stop {st[1]}, {st[2]} levels{', both' if st[3] else ''}{', daily re-lay' if st[4] else ''}) "
            f"made {money(o['h1'])} then and <b>{money(o['h2'])}</b> in July-December.")

def safe_lots(sym):
    """Lot at which the best setting's worst drawdown (found at the minimum lot on $1,000) is half the balance."""
    p = P[sym]
    if not p['b1'] or not p['vmin'] or p['b1'][5] <= 0: return None
    per = p['b1'][5] / p['vmin']
    return {bal: (0.5 * bal / per) for bal in BALS}

def lots_txt(sym):
    p = P[sym]
    if not p['b1']: return ''
    dd = p['b1'][5]
    return (f"At the minimum lot ({p['vmin']:g}) the best setting's worst drawdown in the year was <b>${dd:,.0f}</b>. A smaller account only survives it if "
            f"profit has built up first; starting just before it would have blown any account under ${dd:,.0f}. To keep that drawdown under half the account "
            f"you need about <b>${2 * dd:,.0f}</b> per minimum lot.")

def page_pair(sym):
    p = P[sym]; A1 = p['A1']
    b = R(sym, 'best|500|low'); d5 = R(sym, 'default|500|low')
    kind, vt = verdict(sym)
    mat = []; det = []
    for sn in ('best', 'default'):
        for bal in BALS:
            cells = ''
            for rk in RISKS:
                r = R(sym, f'{sn}|{bal}|{rk}')
                cells += (f"<td class='n muted'>{r['lot']:g}</td><td class='n {cls(r['net'])}'>{money(r['net'])}</td><td class='n {'neg' if r['blown'] else ''}'>{r['blown']}</td>"
                          if r else "<td></td><td></td><td></td>")
            mat.append(f"<tr><td>{'Best' if sn == 'best' else 'Default'}</td><td class='n'>${bal:,}</td>{cells}</tr>")
            r = R(sym, f'{sn}|{bal}|low')
            if r:
                det.append(f"<tr><td>{'Best' if sn == 'best' else 'Default'}</td><td class='n'>${bal:,}</td><td class='n'>{r['n']:,}</td><td class='n'>{r['win']:.0f}%</td>"
                           f"<td class='n {cls(r['net'])}'>{money(r['net'])}</td><td class='n'>{r['blown']}</td><td class='n'>${abs(r['dd']):,.0f}</td>"
                           f"<td class='n {cls(r['wd'])}'>{money(r['wd'])}</td><td class='n {cls(r['ww'])}'>{money(r['ww'])}</td><td class='n {cls(r['wm'])}'>{money(r['wm'])}</td>"
                           f"<td class='n'>{r['ld']}/{r['nd']}</td><td class='n'>{r['lw']}/{r['nw']}</td><td class='n'>{r['lm']}/{r['nm']}</td></tr>")
    rh = ''.join(f"<th class='n' colspan='3' style='text-align:center'>{rk} · {RISK_MULT[rk]}x min = {RISK_MULT[rk] * p['vmin']:g} lot</th>" for rk in RISKS)
    rh2 = "<th class='n'>Lot</th><th class='n'>Net</th><th class='n'>Blown</th>" * 4
    mo = b.get('mo') or []
    mrow = ''.join(f"<td class='n {cls(v)}'>{money(v)}</td>" for v in mo)
    mhead = ''.join(f"<th class='n'>{m.strftime('%b')}</th>" for m in MONTHS[:len(mo)])
    dmo = (d5 or {}).get('mo') or []
    drow = ''.join(f"<td class='n {cls(v)}'>{money(v)}</td>" for v in dmo)
    return f"""<div class="page"><div class="hdr"><h2>{sym}</h2><span>{fam(sym)} · per pair</span></div>
<div class="box {kind} small"><b>{vt}</b> Best setting: {setting_txt(p['sets']['best'], A1)}. Median spread {p['spr']:.4g}, 1-minute range {A1:.4g}
({p['spr'] / A1 * 100:.0f}% of it), {p['ticks'] / 1e6:.1f} million ticks. {p['npos']} of {p['nall']} settings made money in both halves without blowing $1,000 at the minimum lot.
{lots_txt(sym)} {oos_txt(sym)}</div>
{chart(sym)}
<h3>Month by month · $500 account, minimum lot</h3>
<table><tr><th>Setting</th>{mhead}</tr><tr><td>Best</td>{mrow}</tr><tr><td>Default</td>{drow}</tr></table>
<h3>Net result and times blown, every account size and risk level (a blown account is replaced by a fresh one; net counts every deposit lost)</h3>
<table class="small"><tr><th>Setting</th><th class="n">Start</th>{rh}</tr><tr><th></th><th></th>{rh2}</tr>{''.join(mat)}</table>
<h3>Minimum lot in detail</h3>
<table class="small"><tr><th>Setting</th><th class="n">Start</th><th class="n">Trades</th><th class="n">Win</th><th class="n">Net</th><th class="n">Blown</th><th class="n">Max DD</th>
<th class="n">Worst day</th><th class="n">Worst week</th><th class="n">Worst month</th><th class="n">Losing days</th><th class="n">Losing wks</th><th class="n">Losing mths</th></tr>{''.join(det)}</table>
<p class="muted small" style="margin:0">Best, $500, minimum lot: worst day {b['wd_d']}, worst week ending {b['ww_d']}, worst month {b['wm_d']}.
Risk levels are lot sizes: low = Deriv's minimum lot ({p['vmin']:g}), medium 2x, high 5x, very high 10x, the same on every account size.</p></div>"""

def main(out_pdf):
    syms = list(P)
    order = {'Volatility': 0, 'Crash': 1, 'Boom': 2, 'Step': 3, 'Jump': 4}
    syms.sort(key=lambda s: (order.get(fam(s), 9), 0 if s.startswith('Volatility 90 (1s)') else 1, s))
    # overview
    ov = []
    for s in syms:
        p = P[s]; b1 = p['b1'] or [0] * 7; d1 = p['d1'] or [0] * 7; l = R(s, 'best|500|low'); l2 = R(s, 'best|200|low')
        k, _ = verdict(s)
        tag = {'good': '<span class="pos">works</span>', 'warn': '<span style="color:#8a5a00;font-weight:600">risky</span>', 'bad': '<span class="neg">no</span>'}[k]
        st = p['sets']['best']; o = oos(s)
        ov.append(f"<tr><td>{short(s)}</td><td>{tag}</td><td class='small' style='white-space:nowrap'>{st[0]:g}x · {st[1]} · {st[2]}{' · both' if st[3] else ''}{' · daily' if st[4] else ''}</td>"
                  f"<td class='n'>{p['npos']}</td><td class='n'>{p['vmin']:g}</td>"
                  f"<td class='n {cls(b1[1])}'>{money(b1[1])}</td><td class='n {cls(b1[2])}'>{money(b1[2])}</td><td class='n {cls(b1[3])}'>{money(b1[3])}</td><td class='n'>${b1[5]:,.0f}</td>"
                  f"<td class='n {cls(l['net'])}'>{money(l['net'])}</td><td class='n {'neg' if l['blown'] else ''}'>{l['blown']}</td><td class='n {cls(l['ww'])}'>{money(l['ww'])}</td>"
                  f"<td class='n {'neg' if l2['blown'] else ''}'>{l2['blown']}</td>"
                  f"<td class='n {cls(d1[1])}'>{money(d1[1])}</td><td class='n'>{d1[4]}</td>"
                  f"<td class='n {cls(o['h2'] if o else 0)}'>{money(o['h2']) if o else '-'}</td></tr>")
    good = [s for s in syms if verdict(s)[0] == 'good']
    H = [f"""<div class="page cover"><div class="brand">ALGOEDGE · ALPHAVANTIQ</div><h1>Scalping Bot on the<br/>synthetic indices</h1>
<div class="sub">Volatility, Crash, Boom, Step and Jump · every tick from 1 January to 18 December 2026 · $200, $500, $700 and $1,000 accounts at four risk levels ·
weekly and monthly results, worst day, week and month, and how often each account blows</div>
<div style="margin-top:30mm;font-size:10pt;color:#aab6c8">Prepared for Chris · 18 December 2026 · Deriv MT5 ticks (demo terminal), real bid/ask spreads</div></div>"""]
    H.append(f"""<div class="page"><div class="hdr"><h2>The short answer</h2><span>Summary</span></div>
<div class="box {'good' if good else 'bad'}"><b>{len(good)} of {len(syms)} indices</b> passed every check: money in both halves of 2026 on a $500 account at the
minimum lot without a blow, more than three of the 96 settings working, the setting picked in June still making money afterwards, and no profit that came only from
the grid sitting idle{': <b>' + ', '.join(short(s) for s in good) + '</b>' if good else ''}.</div>
{SUMMARY_TXT}
<table class="small"><thead><tr><th rowspan="2">Index</th><th rowspan="2">Verdict</th><th rowspan="2">Best setting<br/>step · stop · levels</th><th class="n" rowspan="2">Settings<br/>that worked</th><th class="n" rowspan="2">Min lot</th>
<th class="n" colspan="4" style="text-align:center">Best · $1,000 · min lot</th><th class="n" colspan="3" style="text-align:center">Best · $500 · min lot</th><th class="n">$200</th><th class="n" colspan="2" style="text-align:center">Default · $1,000</th><th class="n">Picked in June</th></tr>
<tr><th class="n">Net</th><th class="n">Jan-Jun</th><th class="n">Jul-Dec</th><th class="n">Max DD</th><th class="n">Net</th><th class="n">Blown</th><th class="n">Worst wk</th><th class="n">Blown</th><th class="n">Net</th><th class="n">Blown</th><th class="n">Jul-Dec</th></tr></thead>{''.join(ov)}</table>
<p class="muted small">Step = grid distance as a multiple of the index's median 1-minute range; stop = stop and trail distance in steps; "daily" = unfilled grid re-laid once a day.
"Settings that worked" = how many of the 96 combinations made money in both halves of the year without blowing $1,000 at the minimum lot.
"Picked in June" = the fairness check: take the setting that did best in January-June and look only at what it made afterwards, July-December ($1,000, minimum lot).</p></div>""")
    if FEEDBACK: H.append(FEEDBACK)
    H.append(METHOD)
    for s in syms:
        H.append(page_pair(s))
    html = f"<!DOCTYPE html><html><head><meta charset='utf-8'><style>{CSS}</style></head><body>{''.join(H)}</body></html>"
    open(os.path.join(HERE, 'out', 'scalp', 'report.html'), 'w').write(html)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch(); pg = b.new_page(); pg.goto('file://' + os.path.join(HERE, 'out', 'scalp', 'report.html')); pg.wait_for_timeout(500)
        pg.pdf(path=out_pdf, format='A4', print_background=True, prefer_css_page_size=True); b.close()
    print(out_pdf)

METHOD = """<div class="page"><div class="hdr"><h2>How it was tested</h2><span>Method</span></div>
<div class="grid2"><div class="box"><b>The bot's own rules</b> (backend/scalper): stop orders on both sides, the first 1.2 steps from the price, each fill carries its stop,
the stop trails behind the best price, the side that was taken out is laid again at the new price ("reopen") or both sides move ("both"), a 20% daily loss
limit closes everything for the day, and the account is blown when equity reaches zero. Synthetics trade 24/7, so there is no session or news pause.</div>
<div class="box"><b>The data</b>: every tick of each index from 1 Jan to 18 Dec 2026 from Deriv's MT5 (your demo terminal), with the real bid and ask, so the spread
is paid on every fill exactly as it was quoted. A stop order fills at its price, or at the first price past it when the index jumps over it (Crash, Boom and
Jump spikes), and stop-losses close at the tick that crosses them, so gaps cost what they really cost.</div></div>
<h3>Settings tried on every index (96 per index, $1,000, minimum lot)</h3>
<table class="small"><tr><th>Setting</th><th>Values</th></tr>
<tr><td>Grid distance (step)</td><td>0.5, 1, 2, 4 x the index's median 1-minute range (gold's bot default is 1x)</td></tr>
<tr><td>Stop and trailing distance</td><td>2, 4, 8 steps (gold default 4)</td></tr><tr><td>Levels per side</td><td>5, 20 (default 20)</td></tr>
<tr><td>Mode</td><td>reopen (default), both</td></tr><tr><td>Unfilled grid</td><td>left where it is (the bot today) or re-laid at the price once a day (new option)</td></tr></table>
<p>"Best" = the setting that made money in January-June and in July-December without blowing the account, with the most profit for its drawdown.
"Default" = gold's settings scaled to the index (1x the 1-minute range, stop 4 steps, 20 levels, reopen). Both were then run on <b>$200, $500, $700 and $1,000</b>
at four risk levels set by lot size: low = Deriv's minimum lot for the index, medium = 2x, high = 5x, very high = 10x. A blown account is replaced with a fresh one of the same size and the test carries on, so "Blown" counts how many times the account
would have been lost, and "Net" counts every lost deposit.</p>
<div class="box warn">These are backtests on past ticks. A grid bot's result depends on every small move, so expect the weekend demo to differ, and judge it
against these weekly numbers.</div></div>"""

if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, 'out', 'scalp', 'Scalping-Bot-Synthetics.pdf'))
