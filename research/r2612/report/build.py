"""Build the December 2026 research report: report.html -> AlgoEdge-Strategy-Research-Dec-2026.pdf (Chromium print)."""
import base64, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))

def img(name, w='100%'):
    b = base64.b64encode(open(os.path.join(HERE, name), 'rb').read()).decode()
    return f'<img src="data:image/png;base64,{b}" style="width:{w}"/>'

CSS = r"""
@page { size: A4; margin: 16mm 15mm 16mm 15mm; }
@page :first { margin: 0; }
* { box-sizing: border-box; }
body { font-family: 'Inter', 'Helvetica Neue', Arial, sans-serif; color: #1d2433; font-size: 9.9pt; line-height: 1.45; margin: 0; }
h1 { font-size: 21pt; margin: 0 0 4mm; color: #0e1a2b; letter-spacing: -0.3px; }
h2 { font-size: 15pt; margin: 0 0 3mm; color: #0e1a2b; letter-spacing: -0.2px; }
h3 { font-size: 11.5pt; margin: 4mm 0 1.5mm; color: #0e1a2b; }
p { margin: 0 0 2.6mm; }
.page { page-break-after: always; }
.page:last-child { page-break-after: auto; }
.kicker { font-size: 8.5pt; letter-spacing: 1.6px; text-transform: uppercase; color: #b7791f; font-weight: 700; margin-bottom: 1.5mm; }
.lead { font-size: 11pt; color: #3c4658; }
.muted { color: #667085; }
.small { font-size: 8.8pt; }
/* cover */
.cover { height: 297mm; background: linear-gradient(160deg, #0b1424 0%, #13233d 55%, #1b3357 100%); color: #e8edf5; padding: 30mm 22mm; position: relative; overflow: hidden; }
.cover .brand { font-weight: 800; letter-spacing: 3px; font-size: 10pt; color: #d4a74a; }
.cover h1 { color: #fff; font-size: 34pt; line-height: 1.12; margin: 26mm 0 6mm; }
.cover .sub { font-size: 13pt; color: #b8c4d6; max-width: 150mm; }
.cover .tiles { display: grid; grid-template-columns: repeat(4, 1fr); gap: 5mm; margin-top: 26mm; }
.cover .tile { border: 1px solid rgba(212,167,74,0.35); border-radius: 4mm; padding: 5mm; background: rgba(255,255,255,0.03); }
.cover .tile b { display: block; font-size: 20pt; color: #fff; }
.cover .tile span { font-size: 8.6pt; color: #aab6c8; }
.cover .foot { position: absolute; bottom: 22mm; left: 22mm; right: 22mm; font-size: 9pt; color: #8f9bb0; display: flex; justify-content: space-between; }
.cover .ring { position: absolute; right: -60mm; top: -40mm; width: 170mm; height: 170mm; border-radius: 50%; border: 1px solid rgba(212,167,74,0.18); }
.cover .ring2 { position: absolute; right: -30mm; top: -10mm; width: 110mm; height: 110mm; border-radius: 50%; border: 1px solid rgba(212,167,74,0.12); }
/* verdict list */
.verdicts { display: grid; grid-template-columns: 1fr; gap: 1.8mm; }
.v { display: grid; grid-template-columns: 24mm 1fr; gap: 3mm; padding: 1.9mm 3mm; border-radius: 2.5mm; background: #f6f8fb; border-left: 3px solid #c9d2df; }
.v .tag { font-size: 7.8pt; font-weight: 800; letter-spacing: 0.8px; text-transform: uppercase; padding: 1mm 1.6mm; border-radius: 1.5mm; align-self: start; text-align: center; }
.v p { margin: 0; font-size: 9.05pt; line-height: 1.4; }
.t-go { background: #e3f6e8; color: #0b6b22; } .v.go { border-left-color: #1f9d43; }
.t-warn { background: #fff3da; color: #8a5a00; } .v.warn { border-left-color: #e0a100; }
.t-no { background: #fde6e6; color: #a21d1d; } .v.no { border-left-color: #d64545; }
.t-new { background: #e4efff; color: #1d4f9c; } .v.new { border-left-color: #257de0; }
/* tables */
table { width: 100%; border-collapse: collapse; font-size: 8.9pt; margin: 1mm 0 3mm; }
th { text-align: left; color: #475467; font-weight: 700; border-bottom: 1.5px solid #cfd6e1; padding: 1.4mm 1.6mm; background: #f6f8fb; }
td { border-bottom: 1px solid #e7ebf1; padding: 1.3mm 1.6mm; vertical-align: top; }
td.n, th.n { text-align: right; font-variant-numeric: tabular-nums; }
tr.hl td { background: #f0f7ff; font-weight: 600; }
.pos { color: #0b7a29; font-weight: 600; } .neg { color: #b42318; font-weight: 600; }
/* cards */
.grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 4mm; }
.grid3 { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 3.5mm; }
.card { border: 1px solid #e2e7ef; border-radius: 3mm; padding: 3.6mm 4mm; background: #fff; }
.card h3 { margin-top: 0; }
.card ul { margin: 0; padding-left: 4.5mm; } .card li { margin-bottom: 1mm; font-size: 9.4pt; }
.callout { background: #0f1b2e; color: #e6ecf5; border-radius: 3mm; padding: 4mm 5mm; margin: 3mm 0; }
.callout b { color: #f1c56b; }
.note { background: #fff8e8; border: 1px solid #f3dba5; border-radius: 3mm; padding: 3mm 4mm; font-size: 9.4pt; margin: 2mm 0 3mm; }
.fig { margin: 2mm 0 1mm; text-align: center; }
.cap { font-size: 8.4pt; color: #667085; margin: 0 0 3mm; }
.rule { display: grid; grid-template-columns: 7mm 1fr; gap: 2mm; margin-bottom: 1.4mm; font-size: 9.4pt; }
.rule .num { width: 6mm; height: 6mm; border-radius: 50%; background: #13233d; color: #f1c56b; font-weight: 800; font-size: 8pt; display: flex; align-items: center; justify-content: center; }
.pill { display: inline-block; font-size: 7.8pt; font-weight: 700; padding: 0.6mm 2mm; border-radius: 10mm; background: #eef2f7; color: #344054; margin-right: 1mm; }
.flow { display: grid; grid-template-columns: repeat(5, 1fr); gap: 2mm; align-items: stretch; margin: 3mm 0; }
.flow div { background: #f3f6fb; border: 1px solid #dfe6f0; border-radius: 2.5mm; padding: 2.6mm; font-size: 8.6pt; position: relative; }
.flow div b { display: block; color: #13233d; font-size: 9.2pt; margin-bottom: 0.8mm; }
.hdr { display: flex; justify-content: space-between; align-items: baseline; border-bottom: 2px solid #13233d; padding-bottom: 1.5mm; margin-bottom: 4mm; }
.hdr .sec { font-size: 8pt; color: #b7791f; font-weight: 800; letter-spacing: 1.4px; text-transform: uppercase; }
"""

def hdr(num, title):
    return f'<div class="hdr"><h2>{title}</h2><span class="sec">Section {num}</span></div>'

def V(kind, tag, text):
    return f'<div class="v {kind}"><span class="tag t-{kind}">{tag}</span><p>{text}</p></div>'

H = []
# ── cover ─────────────────────────────────────────────────────────────────────
H.append("""
<div class="page cover"><div class="ring"></div><div class="ring2"></div>
<div class="brand">ALGOEDGE · ALPHAVANTIQ</div>
<h1>Strategy Research<br/>&amp; Optimization</h1>
<div class="sub">WICKWALL on forex, gold and US Tech · the five reference videos (SLP, MT, top-down, initial balance) · volatility and Crash/Boom indices · exits you can trigger from a notification</div>
<div class="tiles">
 <div class="tile"><b>5</b><span>reference videos watched and transcribed in full</span></div>
 <div class="tile"><b>1,500+</b><span>strategy variants backtested after spread and slippage</span></div>
 <div class="tile"><b>10,000+</b><span>random-walk and shuffled-bar control runs</span></div>
 <div class="tile"><b>1</b><span>new feature built: tap-to-trade with your lots and smarter exits</span></div>
</div>
<div class="foot"><span>Prepared for Chris · 18 December 2026</span><span>Data: Deriv MT5 bars, Oct 2021 - Oct 2026</span></div>
</div>""")

# ── executive summary ─────────────────────────────────────────────────────────
H.append(f"""<div class="page">
<div class="kicker">The short answer</div>
<h1>What works, what doesn't, and what changes</h1>
<p class="lead">Every idea you sent was coded and tested the same way: real Deriv data, realistic costs, an earlier period to build on
and a later one it never saw, and - for the synthetic indices - the same rules run on random data, so luck can't pass for an edge.</p>
<div class="verdicts">
{V('go', 'Keep + improve', '<b>US Tech 100 - WICKWALL works, and your exit idea makes it better.</b> One target at the next zone, stop to breakeven at +1R, and close when the opposite setup confirms made <b>+49R</b> over 388 trades (Jan 2024 - Sep 2026) against <b>+8R</b> for the shipped 50/50 split, positive in both halves. It is now the default exit for US Tech.')}
{V('warn', 'Caution', '<b>Gold - the shipped WICKWALL v2 rules lost money before 2026.</b> On five years of data they lost about 106R (2021-2025); 2026 is the year they were fitted on. Only "one target at the next zone" stayed positive (+37R), but 86% of those trades lose and there was a run of 31 losses. Trade gold smaller until it proves itself forward.')}
{V('no', 'Don\'t automate', '<b>Forex (GBPJPY, EURUSD, GBPUSD, AUDUSD) - no version is profitable after costs.</b> Before costs the zones have a small edge (about +0.15R a trade on GBPJPY and EURUSD), but the spread eats 21-32% of every stop. Only 3 of the 160 variants were positive in both test periods, and never on more than one pair.')}
{V('warn', 'Mixed', '<b>4H rejections.</b> Reading the rejection on the 4H candle cuts the cost problem, but it did not give a reliable edge on forex or gold either (2 of 42 variants positive in both periods on GBPJPY, 5 on gold).')}
{V('warn', 'Separate, demo only', '<b>SLP / MT (Mario Satomi), coded rule by rule.</b> The 5-minute SLP scalp loses on forex (-0.07R a trade over 634 trades), is flat on gold and slightly positive on US Tech. The "double break of structure" did no better than a single break; the inducement and bias filters helped on US Tech and gold.')}
{V('go', 'Use as targets', '<b>Initial balance and overnight range (Morad Askar).</b> His figures hold: US Tech breaks one side of its first hour on 96.8% of days and touches the overnight high or low on 93.8%. A breakout trade on them has no edge, but they are good targets. On gold, an IB breakout on days that open inside yesterday\'s IB made +0.09R a trade (239 trades), so it is worth a forward test.')}
{V('no', 'No edge found', '<b>Volatility indices (V90 (1s) and the rest).</b> They behave like a random walk: the measured volatility matches the name, and there is no memory in returns. On V90, 4H zones turned price 58% of the time; on random data with the same volatility, 59%. Every zone and dip-buy result, the live dip-buy included, sits inside the range random data produces.')}
{V('no', 'No edge found', '<b>Crash / Boom (DriftJump).</b> Shuffling the same bars into a random order earns about as much, so the profit comes from the index\'s drift that year, not timing. When spikes jump through stops, which is how they behave, several of the profits turn into losses.')}
{V('new', 'Built', '<b>Tap-to-trade.</b> Every setup alert (in the site bell, as a phone notification and on Telegram) now has a Trade button: you choose the lots and the exit (Smart, One TP, Plan), confirm, and the order goes through the same rule checks as the order panel. It is on a branch and needs your OK to deploy.')}
</div></div>""")

# ── videos ────────────────────────────────────────────────────────────────────
H.append(f"""<div class="page">{hdr(1, 'What the five videos teach, and how each was made testable')}
<p>Each video was opened in Chrome and its full transcript read (46, 11 and 8 minutes on YouTube; 18 minutes and a short clip on TikTok).
A rule only counts if a program can apply it the same way every time, so each idea was turned into exact conditions before testing.</p>
<div class="grid2">
<div class="card"><h3>1 · Mario Satomi: "How to trade like market makers" (MT)</h3><ul>
<li>A key level is an order block / breaker block; it is <b>strong</b> when its leg broke two or more swing points ("double break of structure").</li>
<li>It is <b>valid</b> only with liquidity in front of it (an inducement) that price clears before tapping the level.</li>
<li>Bias on the higher timeframe; the entry timeframe stays close (weekly → daily/12H/6H; daily → 2H/1H/30m).</li>
<li>Entry: market-structure shift on the entry timeframe after the tap; target the next key level.</li></ul>
<p class="small muted">Coded as: order block = last opposite candle before a leg that broke ≥2 earlier swings; inducement = a minor swing formed after the block, in front of it; entry = close beyond the last swing after the tap.</p></div>
<div class="card"><h3>2 · Mario Satomi: "How to do top-down analysis" (SLP)</h3><ul>
<li>1) Read daily structure (higher highs / lower lows). 2) Mark a daily/4H order block or breaker in that direction.</li>
<li>3) When the day taps it, drop to 15m/30m/5m: shift + inducement + small order block → entry; target an older key level.</li></ul>
<h3>3 · "OCL for bias &amp; SLP for entry"</h3><ul>
<li>Weekly OCL (order block) protected by an inducement sets bias; enter on 4H/daily (never below 2H), after a shift, from the breaker block.</li></ul></div>
<div class="card"><h3>4 · @tradinggeek_: "Top-down analysis for sniper entries"</h3><ul>
<li>Weekly/daily: trend, major levels, previous day high/low. 4H/1H: structure and supply/demand (the candle before an impulsive move), Fibonacci 61.8 as confluence.</li>
<li>15m/5m: wait for the momentum shift (no strong candle through the zone; evening star / double top), stop beyond the zone.</li>
<li>Target the <b>nearest</b> opposite zone ("check your blind spots").</li></ul>
<p class="small muted">This is close to WICKWALL already (zone + 15m rejection + next-zone target); its additions, a higher-timeframe trend filter and the nearest-zone target, are tested in sections 2-3.</p></div>
<div class="card"><h3>5 · Morad Askar (FuturesTrader71): "This happens 98% of days"</h3><ul>
<li>Initial balance (first hour of the US cash session): Nasdaq breaks one side 98.2% of days; if it opens inside yesterday's IB, the break tends to be explosive.</li>
<li>Overnight range: touched on ~98% (S&amp;P) / 97.6% (Nasdaq) of days, so he targets it when in a trade.</li></ul>
<p class="small muted">Checked directly on Deriv US Tech, US SP 500 and gold (section 5).</p></div>
</div>
<div class="note"><b>What could not be coded faithfully:</b> "use logic, not a pattern" and "I have ten ways to build bias". Discretion can't be backtested; what is
tested here is the repeatable core of each method. If you trade a part by eye that isn't captured, tell me and I'll add it as a rule.</div>
</div>""")

# ── forex ────────────────────────────────────────────────────────────────────
H.append(f"""<div class="page">{hdr(2, 'WICKWALL on GBPJPY, EURUSD, GBPUSD, AUDUSD')}
<p>Test period: Oct 2021 - Jun 2024 to build on, Jul 2024 - Sep 2026 unseen. Five zone sets (gold-style, US-Tech-style, 4H only, strong 4H
reversals only, 4H + daily trend) × eight exits = 40 variants per pair, all with the WICKWALL 15m/5m confirmations and the two-loss daily stop.
Costs: EURUSD 1.0 pip, GBPUSD 1.4, AUDUSD 1.3, GBPJPY 2.2 per round trip (spread + slippage).</p>
<table><tr><th>Pair</th><th>Rules</th><th class="n">Trades 2021-24</th><th class="n">Avg R</th><th class="n">Total R</th><th class="n">Trades 2024-26</th><th class="n">Avg R</th><th class="n">Total R</th><th class="n">Max DD (R)</th></tr>
<tr><td>GBPJPY</td><td>Gold-style, shipped exits</td><td class="n">732</td><td class="n neg">-0.14</td><td class="n neg">-104</td><td class="n">646</td><td class="n neg">-0.24</td><td class="n neg">-152</td><td class="n">157</td></tr>
<tr><td>EURUSD</td><td>US-Tech-style, shipped exits</td><td class="n">565</td><td class="n neg">-0.18</td><td class="n neg">-100</td><td class="n">432</td><td class="n neg">-0.09</td><td class="n neg">-40</td><td class="n">42</td></tr>
<tr><td>GBPUSD</td><td>Gold-style, shipped exits</td><td class="n">758</td><td class="n neg">-0.18</td><td class="n neg">-139</td><td class="n">546</td><td class="n neg">-0.16</td><td class="n neg">-88</td><td class="n">91</td></tr>
<tr><td>AUDUSD</td><td>US-Tech-style, shipped exits</td><td class="n">569</td><td class="n neg">-0.15</td><td class="n neg">-86</td><td class="n">435</td><td class="n neg">-0.19</td><td class="n neg">-84</td><td class="n">86</td></tr>
</table>
<div class="fig">{img('costs.png', '70%')}</div>
<p class="cap">A typical WICKWALL stop on forex is only 4-6 pips (0.5 × the 15m ATR), so a 1-1.4 pip cost is a fifth to a third of the risk. On US Tech it is 7%.</p>
<div class="fig">{img('fx_gross_net.png', '84%')}</div>
<p class="cap">Average R per trade over 2021-2026, gold-style zones. The idea works a little before costs, especially with one target at the next zone; after costs nothing is left.</p>
<div class="callout"><b>Verdict:</b> don't automate WICKWALL on these pairs. Wider minimum stops (0.75-1.5 ATR, to shrink the cost share) and 4H-only zones
were tested too; nothing was positive in both periods on more than one pair. Forex stays on the Manual Trading page for zone mapping and discussion,
not for alerts or tap-to-trade.</div>
</div>""")

# ── gold & US Tech ───────────────────────────────────────────────────────────
H.append(f"""<div class="page">{hdr(3, 'Gold and US Tech 100: your exit idea, tested')}
<p>You asked for one take-profit (or two), breakeven once in profit, and an early exit on the next opposite rejection. Here is that idea against
the shipped exits on the WICKWALL v2 rules exactly as they run today (same zones, hour filters, trend filter, two-loss stop). Gold: Oct 2021 - Sep 2026; US Tech: Jan 2024 - Sep 2026.</p>
<div class="fig">{img('nas_exits.png', '92%')}</div>
<table><tr><th>US Tech 100 exit</th><th class="n">Trades/yr</th><th class="n">Win</th><th class="n">Breakeven</th><th class="n">Avg R</th><th class="n">Total R</th><th class="n">Before 2025</th><th class="n">2025-26</th><th class="n">Max DD</th><th class="n">Worst run</th></tr>
<tr><td>Shipped: 50% at TP1 (0.75R), BE, 50% to zone</td><td class="n">149</td><td class="n">56%</td><td class="n">0%</td><td class="n">+0.02</td><td class="n">+8</td><td class="n">+2</td><td class="n">+5</td><td class="n">23.5R</td><td class="n">7</td></tr>
<tr><td>Page default: 30% at TP1, BE, 70% to zone</td><td class="n">149</td><td class="n">56%</td><td class="n">0%</td><td class="n">+0.05</td><td class="n">+20</td><td class="n">+8</td><td class="n">+12</td><td class="n">26.8R</td><td class="n">7</td></tr>
<tr class="hl"><td>Smart: 1 TP at zone, BE at +1R, out on opposite setup</td><td class="n">149</td><td class="n">15%</td><td class="n">35%</td><td class="n pos">+0.13</td><td class="n pos">+49</td><td class="n">+27</td><td class="n">+22</td><td class="n">39.1R</td><td class="n">7</td></tr>
<tr><td>1 TP at zone, BE at +1R</td><td class="n">146</td><td class="n">14%</td><td class="n">36%</td><td class="n pos">+0.14</td><td class="n pos">+51</td><td class="n">+24</td><td class="n">+27</td><td class="n">35.7R</td><td class="n">7</td></tr>
<tr><td>1 TP at zone, nothing else</td><td class="n">137</td><td class="n">19%</td><td class="n">0%</td><td class="n">+0.11</td><td class="n">+39</td><td class="n">+6</td><td class="n">+33</td><td class="n">35.4R</td><td class="n">15</td></tr>
</table>
<p class="small muted">"Win" counts trades that made more than +0.05R; breakeven exits are counted separately. Spread 1.5 points per round trip.</p>
</div><div class="page">{hdr(3, 'Gold: the same test over five years')}
<div class="fig">{img('gold_exits.png', '92%')}</div>
<table><tr><th>Gold exit</th><th class="n">Trades/yr</th><th class="n">Win</th><th class="n">Avg R</th><th class="n">2021-24</th><th class="n">2025-26</th><th class="n">2026 only</th><th class="n">Max DD</th><th class="n">Worst run</th></tr>
<tr><td>Shipped: 50% at TP1 (0.5R), BE, 50% to zone</td><td class="n">176</td><td class="n">60%</td><td class="n neg">-0.12</td><td class="n neg">-72</td><td class="n neg">-30</td><td class="n">+4</td><td class="n">112R</td><td class="n">7</td></tr>
<tr class="hl"><td>One TP at the next zone, nothing else</td><td class="n">142</td><td class="n">14%</td><td class="n pos">+0.05</td><td class="n pos">+21</td><td class="n pos">+16</td><td class="n">+35</td><td class="n">54R</td><td class="n">31</td></tr>
<tr><td>Smart (BE at +1R, out on opposite setup)</td><td class="n">161</td><td class="n">10%</td><td class="n neg">-0.06</td><td class="n neg">-29</td><td class="n neg">-20</td><td class="n">+21</td><td class="n">97R</td><td class="n">7</td></tr>
</table>
<p class="small muted">Spread $0.30 per round trip. The shaded band is 2026, the year the shipped v2 rules were chosen on.</p>
</div>""")

H.append(f"""<div class="page">{hdr(3, 'Gold and US Tech 100: what to change')}
<div class="grid2">
<div class="card"><h3>US Tech 100 - switch to the Smart exit</h3><ul>
<li>One target at the next zone; stop to breakeven at +1R; close at market when a WICKWALL setup confirms the other way.</li>
<li>About 6× the profit of the shipped split over 388 trades, and better in both halves. The cost: you win less often (15% full wins, 35% scratches), and drawdowns are a little deeper (39R vs 24R).</li>
<li>"Close on <i>any</i> opposite 15m reversal candle" (without a zone) was worse: it cuts winners too early (-1R in 2025-26).</li>
<li>Now the default for US Tech on tap-to-trade and selectable on the order panel.</li></ul></div>
<div class="card"><h3>Gold - be careful</h3><ul>
<li>The shipped gold rules lost about 106R over 2021-2025 on this data; their 2026 profit came in the year the rules were chosen on. That is the classic sign of a rule set fitted to one year.</li>
<li>The only version positive in all three periods is "one target at the next zone": +0.05R a trade, but 86% of trades lose and there was a run of 31 losses. Few people can trade that by hand.</li>
<li>Suggestion: keep gold alerts, take only setups at daily/weekly or 4H multi-touch zones, half the usual size, one target at the next zone. Tap-to-trade defaults to "One TP" on gold.</li></ul></div>
</div>
<h3>Why your instinct about 4H zones is partly right</h3>
<p>On US Tech, the "first reaction" zones from 1H and 4H carry the edge. On gold, the 15m and 5m confirmations add trades but not quality: the 4H-confirmed version
on gold was positive in both periods for 5 of 42 variants (the best was +15R before mid-2024 and +20R after, with a 3R target and breakeven at +1.5R), which is
not enough to switch to. What did hold everywhere: <b>fewer, larger targets beat splitting the position early.</b></p>
<div class="callout"><b>Two take-profits, done your way:</b> the "Plan" exit still exists (TP1, then breakeven on the rest), and Smart closes the runner on the next opposite
setup. On US Tech, "50% at 1R, breakeven, rest to zone, closed on the opposite setup" made +8.7R / +8.3R in the two halves, positive but well behind one target.</div>
</div>""")

# ── SLP ──────────────────────────────────────────────────────────────────────
H.append(f"""<div class="page">{hdr(4, 'SLP / MT: the 5-minute scalp and the top-down entries')}
<p>Three scales, as the videos describe: <span class="pill">5m scalp: 1H bias, 15m order block, 5m shift</span><span class="pill">intraday: 4H → 1H → 15m</span>
<span class="pill">swing: daily → 4H → 1H</span>. Each was tested with five rule sets to see which parts matter, and four exits (2R, 3R, next opposing level,
3R with breakeven at +1R). Results are pooled per market group.</p>
<div class="fig">{img('slp.png', '80%')}</div>
<p class="cap">Full SLP rules (double-BOS order block, inducement, daily bias, shift), 3R target, after costs. Trade counts: FX 634 / 141 / 48, gold 149 / 28 / 7, US Tech 72 / 14 / 7, volatility (1s) 195 / 40 / 15.</p>
<table><tr><th>5-minute SLP scalp (3R target)</th><th class="n">Trades</th><th class="n">Per year</th><th class="n">Win</th><th class="n">Avg R</th><th class="n">Total R</th><th class="n">Max DD</th><th class="n">Trending days</th><th class="n">Ranging days</th></tr>
<tr><td>Forex, 4 pairs (Oct 2021 - Sep 2026)</td><td class="n">634</td><td class="n">129</td><td class="n">25%</td><td class="n neg">-0.07</td><td class="n neg">-44</td><td class="n">68R</td><td class="n pos">+0.09</td><td class="n neg">-0.14</td></tr>
<tr><td>Gold</td><td class="n">149</td><td class="n">31</td><td class="n">26%</td><td class="n">-0.02</td><td class="n">-3</td><td class="n">25R</td><td class="n">-0.11</td><td class="n">+0.02</td></tr>
<tr><td>US Tech 100 (Jan 2024 - Sep 2026)</td><td class="n">72</td><td class="n">28</td><td class="n">29%</td><td class="n pos">+0.14</td><td class="n pos">+10</td><td class="n">8R</td><td class="n pos">+0.62</td><td class="n">+0.06</td></tr>
<tr><td>Volatility (1s) indices</td><td class="n">195</td><td class="n">262</td><td class="n">25%</td><td class="n">-0.01</td><td class="n">-2</td><td class="n">26R</td><td class="n">-0.06</td><td class="n">0.00</td></tr>
</table>
<div class="grid2">
<div class="card"><h3>Which SLP rules carry weight</h3><ul>
<li><b>Double vs single break of structure:</b> no consistent difference (FX -0.07 vs -0.08R; gold intraday worse with double).</li>
<li><b>Inducement:</b> helped on US Tech intraday (+0.99R vs +0.26R a trade) and FX scalps; small samples.</li>
<li><b>Daily bias filter:</b> helped on US Tech and gold; neutral on FX.</li>
<li><b>Regime:</b> SLP does better when the market is trending (20-day efficiency ≥ 0.3). On FX that filter gave +0.05R before 2024 and +0.16R after (191 trades), consistent but thin.</li></ul></div>
<div class="card"><h3>Decision</h3><ul>
<li>Keep SLP <b>separate</b> from WICKWALL; don't merge it into the main system.</li>
<li>Not worth automating on FX or gold. On US Tech the scalp and intraday versions were positive, but on 14-72 trades: forward test on demo only.</li>
<li>One SLP rule worth adding to WICKWALL on US Tech: take sells and buys only with the daily bias (already in the shipped rules: "with the daily trend, or A+ against it").</li>
<li>The swing scale produced too few trades (7-48 in five years) to judge.</li></ul></div>
</div></div>""")

# ── IB ───────────────────────────────────────────────────────────────────────
H.append(f"""<div class="page">{hdr(5, 'Initial balance and overnight range (Morad Askar)')}
<div class="fig">{img('ib.png', '78%')}</div>
<table><tr><th>Market (Deriv, Jan 2024 - Sep 2026; gold from Oct 2021)</th><th class="n">Days</th><th class="n">IB one side broken</th><th class="n">Both sides</th><th class="n">Overnight high/low touched</th></tr>
<tr><td>US Tech 100</td><td class="n">656</td><td class="n">96.8%</td><td class="n">20.3%</td><td class="n">93.8%</td></tr>
<tr><td>US SP 500</td><td class="n">656</td><td class="n">98.0%</td><td class="n">28.0%</td><td class="n">95.4%</td></tr>
<tr><td>Gold (same New York clock)</td><td class="n">1,235</td><td class="n">92.6%</td><td class="n">15.5%</td><td class="n">78.5%</td></tr></table>
<table><tr><th>IB breakout trade: first 5m close outside the IB, stop at the IB middle, target 1× IB range, out at 16:00 NY</th><th class="n">Trades</th><th class="n">Win</th><th class="n">Avg R</th><th class="n">Total R</th><th class="n">Max DD</th></tr>
<tr><td>US Tech 100, all days</td><td class="n">613</td><td class="n">43%</td><td class="n neg">-0.06</td><td class="n neg">-38</td><td class="n">40R</td></tr>
<tr><td>US Tech 100, open inside yesterday's IB</td><td class="n">140</td><td class="n">47%</td><td class="n">+0.04</td><td class="n">+5</td><td class="n">8R</td></tr>
<tr class="hl"><td>Gold, open inside yesterday's IB</td><td class="n">239</td><td class="n">52%</td><td class="n pos">+0.09</td><td class="n pos">+22.5</td><td class="n">8R</td></tr>
<tr><td>Gold, all other days</td><td class="n">846</td><td class="n">46%</td><td class="n">-0.03</td><td class="n neg">-25</td><td class="n">41R</td></tr></table>
<div class="grid2">
<div class="card"><h3>How to use it</h3><ul>
<li>A 97% chance that the IB breaks doesn't make the break tradable: which side, and how far, is still a coin toss.</li>
<li>Use the levels as <b>targets and filters</b>: when a WICKWALL US Tech trade is open and the overnight high/low or an unbroken IB side lies ahead, that level is
very likely to be reached, so it is a natural first target. They will be in the morning brief.</li>
<li>His "open inside yesterday's IB = explosive" held on gold (above) and weakly on US Tech.</li></ul></div>
<div class="card"><h3>Candidate for a forward test</h3><ul>
<li>Gold IB break on days that open inside yesterday's IB: 239 trades, +0.09R, max DD 8R. One test among many, so it needs a demo run before any money goes on it.</li></ul></div>
</div></div>""")

# ── synthetics ───────────────────────────────────────────────────────────────
H.append(f"""<div class="page">{hdr(6, 'Volatility indices: V90 (1s), V75 (1s), V50 (1s) and the rest')}
<p>You asked me to find what works on the volatility indices and copy the V90 (1s) dip-buy edge to the 50 and 75 versions. I tested everything you named
(WICKWALL zones with 4H rejections, SLP, the dip-buy) on ten indices, Jan-Oct 2026, and then ran the exact same rules on 40-100 random walks with
the same volatility. If a strategy can't beat random data, its profits are luck.</p>
<table><tr><th>Check on real data</th><th class="n">V90 (1s)</th><th class="n">V75 (1s)</th><th class="n">V50 (1s)</th><th class="n">V25 (1s)</th><th class="n">V100 (1s)</th><th>Random walk</th></tr>
<tr><td>Measured yearly volatility</td><td class="n">90%</td><td class="n">82%</td><td class="n">50%</td><td class="n">25%</td><td class="n">100%</td><td>= the name</td></tr>
<tr><td>Variance ratio, 4 hours (trend &gt; 1, mean-reverting &lt; 1)</td><td class="n">0.97</td><td class="n">1.07</td><td class="n">0.95</td><td class="n">0.96</td><td class="n">1.00</td><td>1.00</td></tr>
<tr><td>Correlation of one 1h move with the next</td><td class="n">0.00</td><td class="n">0.02</td><td class="n">-0.02</td><td class="n">0.00</td><td class="n">-0.01</td><td>0.00</td></tr></table>
<div class="fig">{img('zone_respect.png', '80%')}</div>
<p class="cap">Price turns at 4H first-reaction zones about 58% of the time on V90 (1s), and on random data that has no zones at all, 59%. That is what "respecting zones" looks like by chance.</p>
<div class="grid2">
<div class="card"><h3>WICKWALL-4H on volatility indices</h3><ul>
<li>42 variants per index (3 zone sets × trend filter × 7 exits).</li>
<li>V90 (1s): average across variants -15.6R; random walks -2.9R (range -17.7 to +14.5). Not one variant beat 95% of random walks.</li>
<li>V50 (1s) looked best (+7.4R average, 2 of 42 variants beat 95% of random walks), about what you'd expect by chance from 42 tries.</li></ul></div>
<div class="card"><h3>The dip-buy (QL_DipBuy), live on V90 (1s)</h3><ul>
<li>On random walks it still wins about 60% of trades: buying dips and selling at the 5-day average produces many small wins and rare large losses whatever the market does.</li>
<li>Over 5 simulated years on a V90-like random walk: median drawdown 61% at 1x size, ending anywhere from -53% to +110%.</li>
<li>Real V90 (1s), Jan-Sep 2026: 8 trades, +7.7%, the 79th percentile of random walks. V75 (1s): +8.3%, 82nd. Nothing is outside the random range.</li></ul></div>
</div>
</div>""")

H.append(f"""<div class="page">{hdr(6, 'About this morning\'s V90 trade, and what I can honestly offer')}
<p>You took a V90 (1s) buy by hand this morning after a weak 4H rejection the live strategy had skipped, and it paid more than a typical gold or US Tech run.
That is a real win, and I'm not dismissing it. But one good trade, or a good month, is exactly what a random walk hands out regularly:
they also "trend in one direction for a long time", because a random walk wanders far from where it started and rarely comes straight back.
The test that matters is whether the rule wins more often or bigger than chance across hundreds of trades, and on nine months of data no rule did.</p>
<div class="fig">{img('dipbuy.png', '80%')}</div>
<p class="cap">Dip-buy with a 50-day filter (more trades than the live 200-day setting) on V90 (1s), after spread and the -9%/yr long swap, against 100 random walks.</p>
<div class="callout">Deriv states these indices are generated with constant volatility, and every check agrees: the volatility matches the name, there is no
memory in the moves, and zones hold as often as on noise. Under those conditions the expected profit of any entry and exit rule is zero before costs and
negative after them. I could hand you a backtest that looks profitable (several variants do), but it would be one of the lucky draws you see above,
so I won't call it an edge.</div>
<h3>If you keep trading the volatility indices</h3>
<div class="rule"><span class="num">1</span><span><b>Fixed, small risk per trade</b>, sized from the stop, never from conviction; a hard daily loss limit (two losses = done, as on gold).</span></div>
<div class="rule"><span class="num">2</span><span><b>Never add to a loser or widen a stop.</b> On a random walk, averaging down turns many small wins into one account-sized loss.</span></div>
<div class="rule"><span class="num">3</span><span><b>Watch the swap.</b> -9%/yr on V90 (1s) longs, about -0.025% a day, works against holding for days.</span></div>
<div class="rule"><span class="num">4</span><span><b>Keep a journal of your discretionary V90 trades.</b> If after 100+ trades your hand-picked 4H rejections beat chance, that is your edge, not a rule's, and it would show up. The journal and tap-to-trade make that easy to record.</span></div>
</div><div class="page">{hdr(6, 'Crash / Boom (DriftJump)')}
<div class="fig">{img('crashboom.png', '86%')}</div>
<p class="cap">"Ride the grind" with the DriftJump stop and 5R target, Jan-Sep 2026, real bar order vs the same bars shuffled 30 times, with stops filled where a spike jumps to. Crash 1000's profit (+43R) is matched by shuffled bars (median +25R, up to +102R): the index rose that year, and any long position caught it.</p>
<p>Twenty-four DriftJump-style variants per index were tested (stop width, target, time limit). No variant beat 95% of shuffled orders on Crash 300/500 or
Boom 300/1000 (4 of 24 did on Crash 1000 and 2 on Boom 500, about what chance gives across 144 tries); with realistic spike fills, Crash 500, Crash 300 and Boom 1000 lose. If you want to keep DriftJump running, keep it at the smallest size
as a live experiment, and judge it against "would holding the index have done the same?".</p>
</div>""")

# ── feature ──────────────────────────────────────────────────────────────────
H.append(f"""<div class="page">{hdr(7, 'Built: tap-to-trade from your notifications')}
<p>Every WICKWALL setup alert now carries a one-time <b>ticket</b>. You can take the trade from wherever the alert reaches you, at your own lot size, and the
order goes through exactly the same checks as the Manual Trading order panel.</p>
<div class="flow">
<div><b>1 · Setup confirms</b>15m rejection at a zone on gold or US Tech; the engine stores it and creates a ticket.</div>
<div><b>2 · Alert</b>Site bell + phone notification ("Trade it" button) and a Telegram card with lot buttons.</div>
<div><b>3 · You choose</b>Lots (half / usual / double / any), exit mode (Smart, One TP, Plan).</div>
<div><b>4 · Confirm</b>Telegram asks once more; the site shows the live price and minutes left.</div>
<div><b>5 · Placed</b>Today's rules, stop from the setup, target from the zone map, journal row. Reply shows the tickets.</div>
</div>
<div class="grid3">
<div class="card"><h3>Exit modes</h3><ul>
<li><b>Smart</b>: one target at the next zone, breakeven at +1R, closed at market when the opposite setup confirms. Default on US Tech.</li>
<li><b>One TP</b>: one target at the next zone. Default on gold.</li>
<li><b>Plan</b>: your 2-3 take-profits; the rest goes to breakeven after TP1.</li></ul></div>
<div class="card"><h3>Safety</h3><ul>
<li>A ticket fires <b>once</b> (it is claimed before the order is sent, so site and Telegram can't both place it).</li>
<li>Refused if expired (30 min), if price already went through the stop, or if it ran more than 0.5R past the entry.</li>
<li>Telegram buttons work only from your configured chats, and always ask to confirm.</li>
<li>Your daily rules (losses, trade limits, a reason) still apply.</li></ul></div>
<div class="card"><h3>Where it is</h3><ul>
<li>Branch <span class="pill">feat/tap-to-trade</span>, on top of dev.</li>
<li>Backend: tickets.py, tg_trade.py, engine (smart exits), order route; frontend: TradeTicket dialog, bell, order panel, phone links.</li>
<li>Tests: 9 new; all 177 Manual Trading and frontend tests pass.</li>
<li><b>Not deployed</b>: waiting for your OK (demo first).</li></ul></div>
</div>
<div class="note"><b>Synthetic and other strategies:</b> the ticket system is generic (symbol, side, stop, targets), so any strategy's alert can carry a Trade button.
I've only wired it to WICKWALL on gold and US Tech, the markets where the research found an edge. Adding it to V90 or Crash/Boom alerts is a small change if you want
it for discretionary trading, but given section 6 I'd keep those alerts informational.</div>
<h3>Next, in the order you asked</h3>
<div class="rule"><span class="num">1</span><span><b>Deploy tap-to-trade to demo</b>, then live after a week of alerts working on your phone and Telegram.</span></div>
<div class="rule"><span class="num">2</span><span><b>Forward test</b> the US Tech Smart exit and the gold IB-inside-IB break on demo for 4-6 weeks; compare to the backtest each Friday.</span></div>
<div class="rule"><span class="num">3</span><span><b>H4 / H1 / M15 zone display</b> (from your instruction document): show only the zone types that tested well, with one colour per timeframe, and remove zones once they break.</span></div>
<div class="rule"><span class="num">4</span><span><b>Research API and daily briefing</b> (your second message): an API on the server so I can run backtests, read the journal and database, and send you per-strategy briefings with no laptop needed, plus an early briefing every day on Telegram and the site covering news by session (Asia, London, New York), holidays and thin liquidity, bias, key levels, and the zones most likely to reverse or continue for each strategy.</span></div>
</div>""")

# ── method ───────────────────────────────────────────────────────────────────
H.append(f"""<div class="page">{hdr(8, 'How the testing was done')}
<div class="grid2">
<div class="card"><h3>Data</h3><ul>
<li>Deriv MT5 5-minute bars. Forex and gold: Oct 2021 - Sep 2026. US Tech 100 / US SP 500: Jan 2024 - Sep 2026. Synthetic indices: Jan - Oct 2026 (all the history cached on the platform).</li>
<li>15m, 1H, 4H and daily candles built from the 5m bars; every zone is used only after the candle that confirms it has closed (no look-ahead).</li></ul></div>
<div class="card"><h3>Costs and fills</h3><ul>
<li>Round-trip spread + slippage: EURUSD 1.0 pip, GBPUSD 1.4, AUDUSD 1.3, GBPJPY 2.2, gold $0.30, US Tech 1.5 points; synthetics 1.3 × the median bar spread.</li>
<li>Stop and target in the same 5m bar = stop (conservative). Crash/Boom: a stop hit by a spike fills at the spike's end.</li>
<li>One position at a time per market; two losses = done for the day (as in WICKWALL).</li></ul></div>
<div class="card"><h3>Out-of-sample</h3><ul>
<li>Forex: built on Oct 2021 - Jun 2024, checked on Jul 2024 - Sep 2026. Gold / US Tech exits: before vs after 1 Jan 2025, and 2026 alone.</li>
<li>A variant only counts as working if it is positive in <b>both</b> periods, after costs.</li></ul></div>
<div class="card"><h3>Controls for luck</h3><ul>
<li>Volatility indices: random walks with the same volatility and a fair price (40 per index for zones, 100 for the dip-buy).</li>
<li>Crash/Boom: the same 5m bars in random order (30 per index), which keeps the drift, spikes and costs but removes any timing.</li>
<li>With hundreds of variants, some look good by chance; that's why single best cells aren't reported as edges.</li></ul></div>
</div>
<h3>Where the code and results are</h3>
<table style="font-size:8.3pt"><tr><th>What</th><th>Where (branch feat/tap-to-trade)</th></tr>
<tr><td>Video rules, as extracted</td><td>research/videos/NOTES-2026-12-18.md</td></tr>
<tr><td>WICKWALL on forex; gold / US Tech exit study; costs; wider stops</td><td>research/wickwall_fx/run_fx.py, run_v2_exits.py, gross.py, widestop.py</td></tr>
<tr><td>4H rejection model; SLP / MT; initial balance</td><td>research/r2612/ww4h.py, slp.py, run_slp2.py, ib_stats.py</td></tr>
<tr><td>Volatility indices vs random walks; dip-buy; Crash/Boom</td><td>research/r2612/synth_null.py, dipbuy_null.py, crashboom.py</td></tr>
<tr><td>Tap-to-trade</td><td>backend/wickwall/tickets.py, tg_trade.py; frontend/src/components/manual/TradeTicket.jsx; tests/test_wickwall_tickets.py</td></tr></table>
<h3>Limits worth knowing</h3>
<ul class="small">
<li>Synthetic data covers nine months; the random-walk controls make up for the short history, but a longer pull from the server would tighten the numbers.</li>
<li>US Tech has 2.7 years of data; the Smart exit's lead is consistent but rests on about 390 trades.</li>
<li>The gold result here (shipped rules negative before 2026) disagrees with the earlier WICKWALL report's figures for 2026; the data and period differ (this set ends in September). It is worth re-running both on the server's newest data before changing size.</li>
</ul>
<p class="muted small" style="margin-top:3mm">This report is research, not financial advice. Past results, in backtests especially, don't guarantee future ones.</p>
</div>""")

html = f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>AlgoEdge Strategy Research - December 2026</title><style>{CSS}</style></head><body>{''.join(H)}</body></html>"
open(os.path.join(HERE, 'report.html'), 'w').write(html)
from playwright.sync_api import sync_playwright
out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, 'AlgoEdge-Strategy-Research-Dec-2026.pdf')
with sync_playwright() as p:
    b = p.chromium.launch(); pg = b.new_page()
    pg.goto('file://' + os.path.join(HERE, 'report.html')); pg.wait_for_timeout(500)
    pg.pdf(path=out, format='A4', print_background=True, prefer_css_page_size=True)
    b.close()
print(out)
