"""Build the December 2026 research report: report.html -> AlgoEdge-Strategy-Research-Dec-2026.pdf (Chromium print)."""
import base64, os, sys, json
HERE = os.path.dirname(os.path.abspath(__file__))

def img(name, w='100%'):
    b = base64.b64encode(open(os.path.join(HERE, name), 'rb').read()).decode()
    mime = 'image/jpeg' if name.endswith('.jpg') else 'image/png'
    return f'<img src="data:{mime};base64,{b}" style="width:{w}"/>'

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
<div class="sub">WICKWALL on forex, gold and US Tech · the five reference videos (SLP, MT, top-down, initial balance) · VOL PLAYBOOK for the volatility indices, on TradingView · Crash/Boom · exits you can trigger from a notification</div>
<div class="tiles">
 <div class="tile"><b>5</b><span>reference videos watched and transcribed in full</span></div>
 <div class="tile"><b>1,500+</b><span>strategy variants backtested after spread and slippage</span></div>
 <div class="tile"><b>500,000+</b><span>strategy combinations tested, the volatility ones on TradingView in dollars</span></div>
 <div class="tile"><b>1</b><span>new feature built: tap-to-trade with your lots and smarter exits</span></div>
</div>
<div class="foot"><span>Prepared for Chris · 18 December 2026</span><span>Data: Deriv MT5 bars, Oct 2021 - Oct 2026</span></div>
</div>""")

# ── executive summary ─────────────────────────────────────────────────────────
H.append(f"""<div class="page">
<div class="kicker">The short answer</div>
<h1>What works, what doesn't, and what changes</h1>
<p class="lead">Every idea you sent was coded and tested the same way: real Deriv data, realistic costs, an earlier period to build on
and a later one it never saw. The volatility indices were tested on TradingView itself, in dollars, with Deriv's lot sizes and spreads.</p>
<div class="verdicts">
{V('go', 'Keep + improve', '<b>US Tech 100 - WICKWALL works, and your exit idea makes it better.</b> One target at the next zone, stop to breakeven at +1R, and close when the opposite setup confirms made <b>+49R</b> over 388 trades (Jan 2024 - Sep 2026) against <b>+8R</b> for the shipped 50/50 split, positive in both halves. It is now the default exit for US Tech.')}
{V('warn', 'Caution', '<b>Gold - the shipped WICKWALL v2 rules lost money before 2026.</b> On five years of data they lost about 106R (2021-2025); 2026 is the year they were fitted on. Only "one target at the next zone" stayed positive (+37R), but 86% of those trades lose and there was a run of 31 losses. Trade gold smaller until it proves itself forward.')}
{V('no', 'Don\'t automate', '<b>Forex (GBPJPY, EURUSD, GBPUSD, AUDUSD) - no version is profitable after costs.</b> Before costs the zones have a small edge (about +0.15R a trade on GBPJPY and EURUSD), but the spread eats 21-32% of every stop. Only 3 of the 160 variants were positive in both test periods, and never on more than one pair.')}
{V('warn', 'Mixed', '<b>4H rejections.</b> Reading the rejection on the 4H candle cuts the cost problem, but it did not give a reliable edge on forex or gold either (2 of 42 variants positive in both periods on GBPJPY, 5 on gold).')}
{V('warn', 'Separate, demo only', '<b>SLP / MT (Mario Satomi), coded rule by rule.</b> The 5-minute SLP scalp loses on forex (-0.07R a trade over 634 trades), is flat on gold and slightly positive on US Tech. The "double break of structure" did no better than a single break; the inducement and bias filters helped on US Tech and gold.')}
{V('go', 'Use as targets', '<b>Initial balance and overnight range (Morad Askar).</b> His figures hold: US Tech breaks one side of its first hour on 96.8% of days and touches the overnight high or low on 93.8%. A breakout trade on them has no edge, but they are good targets. On gold, an IB breakout on days that open inside yesterday\'s IB made +0.09R a trade (239 trades), so it is worth a forward test.')}
{V('go', 'VOL PLAYBOOK v2', '<b>Volatility indices - one TradingView script that picks, per index, the combination of zone, confirmation and trend that made money in every year on TradingView.</b> At $20 risk a trade: <b>V90 (1s) +$4,687</b> (617 trades, 4 a week, every year 2024-2026 positive, worst drawdown $650), V15 (1s) +$1,446, V10 (1s) +$935 at 58-62% wins, V25 (1s) +$919, V25 +$918, V75 +$882, V10 +$864. Sections 6-7.')}
{V('warn', 'Small size', '<b>Crash / Boom (DriftJump).</b> The profits followed the index\'s direction that year (Crash 1000 rose, so any long made money). When spikes jump through stops, which is how they behave, Crash 500, Crash 300 and Boom 1000 turn to losses. Keep it at the smallest size and judge it against simply holding the index.')}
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
DIR = json.load(open(os.path.join(os.path.dirname(HERE), 'out', 'direction.json')))
def drow(sym, label, now):
    d = DIR[sym]
    return (f"<tr><td>{label}</td><td class='n'>{d['changes']}</td><td class='n'>{d['med_days']:.0f} days</td><td class='n'>{d['med_run_atr']:.1f} ATR</td>"
            f"<td class='n'>{d['up_pct']:.0f}% / {d['down_pct']:.0f}%</td><td class='n {'pos' if d['chg_pct'] >= 0 else 'neg'}'>{d['chg_pct']:+.0f}%</td><td>{now}</td></tr>")
UP = '<span class="pos">UP</span>'; DN = '<span class="neg">DOWN</span>'; MX = '<span class="muted">mixed</span>'
H.append(f"""<div class="page">{hdr(6, 'Volatility indices: the VOL PLAYBOOK, tested on TradingView')}
<p>You asked for strategies that make money on the volatility indices in a backtest, in real dollars, that you can see on TradingView, with names, for day
or week trades, and with the index's direction. That is what this section is. Everything here was run by TradingView itself on its own DERIV history
(2024 or March 2025 to 18 December 2026), sized in Deriv lots that risk <b>$20 a trade</b>, after Deriv's spread and swap.</p>
<div class="grid2">
<div class="card"><h3>VZR-4H · "Vol Zone Rejection"</h3><ul>
<li><b>Zones</b>: yesterday's high and low, last week's high and low, and the last 6 unbroken 4H swing highs/lows. Drawn as boxes.</li>
<li><b>Sell</b>: a 4H candle wicks up into a zone, closes back below it, and rejects: upper wick at least half the candle, or a bearish engulfing. <b>Buy</b> is the mirror.</li>
<li><b>Stop</b> beyond the wick + 0.1 ATR. <b>Target</b> 1R, 1.5R or 2R. Out after a day (6 candles) or a week (30 candles).</li></ul></div>
<div class="card"><h3>VTR-4H · "Vol Trend Rider"</h3><ul>
<li><b>Direction</b>: UP when the 4H EMA20 is above the EMA50 <i>and</i> yesterday's daily close is above the daily EMA20; DOWN is the mirror. Green or red background, and an UP / DOWN label each time it changes.</li>
<li><b>Buy</b> in an UP direction when a 4H candle dips to the EMA20 and closes back above it as a green candle. <b>Sell</b> the mirror.</li>
<li><b>Stop</b> beyond the last 6 candles + 0.1 ATR; target 1-3R; out after a day or a week.</li></ul></div>
</div>
<h3>Results, as TradingView reports them (the table on your chart)</h3>
<table><tr><th>Index</th><th>Setup (set automatically)</th><th class="n">Trades</th><th class="n">Win %</th><th class="n">2024</th><th class="n">2025*</th><th class="n">2026</th><th class="n">Total</th><th class="n">Worst DD</th></tr>
<tr class="hl"><td>V90 (1s)</td><td>VZR 2R, week</td><td class="n">562</td><td class="n">38-41</td><td class="n pos">+$1,281</td><td class="n pos">+$2,336</td><td class="n pos">+$985</td><td class="n pos">+$4,602</td><td class="n">$857</td></tr>
<tr><td>V25</td><td>VTR 2R, day</td><td class="n">218</td><td class="n">48-53</td><td class="n">-</td><td class="n pos">+$518</td><td class="n pos">+$401</td><td class="n pos">+$918</td><td class="n">$161</td></tr>
<tr><td>V15 (1s)</td><td>VZR 2R, week, daily trend</td><td class="n">299</td><td class="n">37-42</td><td class="n pos">+$161</td><td class="n pos">+$158</td><td class="n pos">+$460</td><td class="n pos">+$779</td><td class="n">$337</td></tr>
<tr class="hl"><td>V150 (1s)</td><td>VTR 1R, week</td><td class="n">195</td><td class="n">53-57</td><td class="n">-</td><td class="n pos">+$356</td><td class="n pos">+$365</td><td class="n pos">+$720</td><td class="n">$178</td></tr>
<tr class="hl"><td>V10 (1s)</td><td>VTR 1R, week</td><td class="n">189</td><td class="n">56-57</td><td class="n">-</td><td class="n pos">+$435</td><td class="n pos">+$279</td><td class="n pos">+$714</td><td class="n">$174</td></tr>
<tr class="hl"><td>V10</td><td>VTR 1R, week</td><td class="n">187</td><td class="n">54-56</td><td class="n">-</td><td class="n pos">+$164</td><td class="n pos">+$226</td><td class="n pos">+$390</td><td class="n">$108</td></tr>
<tr><td>V75</td><td>VZR 1R, day</td><td class="n">410</td><td class="n">51-54</td><td class="n">-</td><td class="n">+$10</td><td class="n pos">+$298</td><td class="n pos">+$308</td><td class="n">$331</td></tr>
<tr><td>V75 (1s)</td><td>VTR 3R, day, breakeven at +1R</td><td class="n">222</td><td class="n">41-43</td><td class="n">-</td><td class="n pos">+$133</td><td class="n pos">+$158</td><td class="n pos">+$291</td><td class="n">$294</td></tr>
</table>
<p class="cap">* 2025 from March for most indices (TradingView's history on Basic). Highlighted: the steadiest (most wins, smallest drawdown for the profit).
Not recommended - lost in at least one year with every setup tried: V25 (1s), V30 (1s), V50, V50 (1s), V100, V100 (1s), V250 (1s).
Only on TradingView since July 2026, too new to judge, paper-trade first: V5, V5 (1s), V15, V30, V90.</p>
</div>""")

H.append(f"""<div class="page">{hdr(6, 'What it looks like on your chart')}
<div class="fig">{img('img/tv_v90_1s_vzr.jpg', '86%')}</div>
<p class="cap">V90 (1s), 4H: VZR zones (boxes; orange = yesterday's high/low, purple = last week's), BUY / SELL triangles where a rejection confirms,
each trade's entry with its lots ("VZR BUY|0.1") and exit (TP, SL or time), the UP / DOWN direction labels, and the results table.</p>
<div class="fig">{img('img/tv_v10_1s_vtr.jpg', '86%')}</div>
<p class="cap">V10 (1s), 4H: VTR in an UP direction - every buy is a dip to the blue EMA20 that closed back above it; target 1R, out within a week. 56-57% of trades win.</p>
<div class="fig">{img('img/tv_v25_vtr.jpg', '86%')}</div>
<p class="cap">V25, 4H: VTR with a 2R target and a one-day limit. The direction turned DOWN on 14 December, so only sells are taken from there.</p>
</div>""")

H.append(f"""<div class="page">{hdr(6, 'The direction of each index, and how long it lasts')}
<p>The VTR direction (EMA20 vs EMA50 on 4H, plus the daily close vs the daily EMA20) answers "which way is it going now, when did it change, and what can I expect".
Measured over January-October 2026:</p>
<table><tr><th>Index</th><th class="n">Changes</th><th class="n">Typical spell</th><th class="n">Typical run in a spell</th><th class="n">Time UP / DOWN</th><th class="n">Jan-Oct move</th><th>Direction on 18 Dec</th></tr>
{drow('Volatility_10_(1s)_Index', 'V10 (1s)', UP)}
{drow('Volatility_10_Index', 'V10', UP)}
{drow('Volatility_150_(1s)_Index', 'V150 (1s)', MX)}
{drow('Volatility_25_Index', 'V25', DN)}
{drow('Volatility_90_(1s)_Index', 'V90 (1s)', DN)}
{drow('Volatility_75_(1s)_Index', 'V75 (1s)', UP)}
{drow('Volatility_50_(1s)_Index', 'V50 (1s)', UP)}
{drow('Volatility_25_(1s)_Index', 'V25 (1s)', DN)}
{drow('Volatility_100_(1s)_Index', 'V100 (1s)', UP)}
{drow('Volatility_15_(1s)_Index', 'V15 (1s)', DN)}
{drow('Volatility_75_Index', 'V75', UP)}
</table>
<p class="cap">"Typical run": how far price went in the direction's favour, in 4H ATRs, from the candle the direction turned (median). "Direction on 18 Dec" is read from the script on TradingView.</p>
<div class="grid2">
<div>{img('direction_10s.png', '100%')}</div><div>{img('direction_90s.png', '100%')}</div>
</div>
<div class="callout"><b>What the direction tells you.</b> On V10, V10 (1s), V150 (1s) and V25 a direction lasts 9-16 days and usually runs 3-6 ATR, so
<b>VTR</b> (buy the pullback with the direction) is the one that pays there. On V90 (1s), V15 (1s) and V75 the direction flips every 4-9 days and only runs about 2 ATR,
so <b>VZR</b> (fade the zone) does better. When the label changes, stop taking trades the old way: on VTR the next signal can only come in the new direction.</div>
</div>""")

H.append(f"""<div class="page">{hdr(6, 'How to use it, sizing, and Crash / Boom')}
<h3>On TradingView</h3>
<div class="rule"><span class="num">1</span><span>Open a DERIV volatility index on the <b>4-hour</b> chart and add <b>VOL PLAYBOOK 4H</b> (it is on your "AE video strategy tests" layout now; the code is <span class="pill">tradingview/vol_playbook_4h.pine</span> - paste it into the Pine Editor on any chart).</span></div>
<div class="rule"><span class="num">2</span><span>Leave <b>Setup</b> on "Auto": it picks the tested setup for that index and says so at the top of the table. "Not recommended" or "short history" shows in orange.</span></div>
<div class="rule"><span class="num">3</span><span>Set <b>Risk per trade</b> to your own dollar risk; the table and the lots in each order label follow it.</span></div>
<div class="rule"><span class="num">4</span><span>Take a trade when a BUY or SELL triangle prints <b>at the candle close</b>: stop and target are drawn as red and green lines. It is an area to act on with your own check, not a certainty.</span></div>
<div class="grid2">
<div class="card"><h3>Sizing: Deriv's minimum lots</h3><ul>
<li>On most of these indices $20 risk is above the minimum lot, so each trade risks about $20.</li>
<li><b>V90 (1s)</b>: the 0.1 minimum lot means most trades risk <b>$35-55</b>, not $20 (losses of $50-135 show in the trade list). Its $857 worst drawdown already includes this; plan for at least $2,000 on that index.</li>
<li>V15, V30 and V25 (1s) also force bigger risk ($37-62 a trade).</li></ul></div>
<div class="card"><h3>Day trades on the 1-hour chart: VDB-D</h3><ul>
<li>"Vol Day Breakout": buy the first 1H close above yesterday's high when the 4H trend is up (sell below yesterday's low when down), one each way a day, out by the day's end.</li>
<li>Highest win rates found: V30 72%, V5 70%, V25 (1s) 69%, V10 (1s) 65% at a 0.5R target (Jan-Oct 2026, Deriv data). TradingView's 1H history on your plan is too short to confirm it, so treat it as a demo strategy (<span class="pill">tradingview/vdb_1h_vol_day_breakout.pine</span>).</li></ul></div>
</div>
<h3>Crash / Boom (DriftJump)</h3>
<p>"Ride the grind" with the DriftJump stop and a 5R target, Jan-Sep 2026, with stops filled where a spike jumps to: Crash 1000 made +43R, and it rose that year,
so the profit mostly came from being long while it rose.</p>
<p>Twenty-four DriftJump variants per index were tested (stop width, target, time limit). With realistic spike fills, Crash 500, Crash 300 and Boom 1000 lose.
Keep DriftJump at the smallest size and compare it with simply holding the index in its direction for the year.</p>
</div>""")

# ── component lab (second request) ───────────────────────────────────────────
H.append(f"""<div class="page">{hdr(7, 'Every strategy taken apart: which pieces make the money')}
<p>You asked me to stop testing whole recipes and instead take each strategy apart: test each confirmation alone, then every combination, on every asset,
and keep the combination that pays on that asset with at least 2-3 trades a week. These were the pieces:</p>
<table style="font-size:8.4pt"><tr><th>Piece</th><th>Options tested</th></tr>
<tr><td><b>Zone</b></td><td>4H swing highs/lows that are still unbroken (the higher lows of an up trend, the lower highs of a down trend) · previous day / week high-low (WICKWALL) · 4H order block followed by a fair value gap · Satomi's order block whose leg broke 2+ swings</td></tr>
<tr><td><b>Confirmation</b></td><td>price just touches and closes back · rejection wick · pin bar · engulfing · morning/evening star · double bottom/top · QL dip into the zone (3 lower closes, RSI(2), close near the low) · Satomi market-structure shift</td></tr>
<tr><td><b>Trend / top-down</b></td><td>none · daily EMA20 · daily structure (HH/HL) · 4H structure · 4H EMA20/50 · daily + 4H structure (Satomi top-down) · daily EMA + 4H structure</td></tr>
<tr><td><b>Entry time frame</b></td><td>4H (swing) · 1H (intraday) · 15m (sniper) · 5m (scalper)</td></tr>
<tr><td><b>Exit</b></td><td>1R, 1.5R, 2R, 3R or the next zone · out after a day or a week · breakeven at +1R or not</td></tr></table>
<p><b>How:</b> forex, gold and the US indices on Deriv data from Oct 2021 (indices Jan 2024) to Sep 2026 - about 16,000 combinations per asset, a combination counts only if it made
money in both halves and in almost every year. Volatility indices: the 4H combinations (4,032 per index) were run <b>on TradingView's own data</b> (Jan 2024 / Mar 2025 to
18 Dec 2026, Deriv lots, spread and swap), then the winner was checked again in the TradingView strategy itself.</p>
<div class="verdicts">
{V('go', 'V90 (1s)', '<b>The best V90 (1s) trade is the simplest one: price comes back to an unbroken 4H swing level and the 4H candle closes back on the right side.</b> 2R target, out within a week: <b>617 trades (4 a week), +$1,507 in 2024, +$1,730 in 2025, +$1,450 in 2026 = +$4,687</b>, worst drawdown $650. Adding a rejection-wick requirement, a trend filter or the QL dip made it worse over three years.')}
{V('warn', 'Your recipe', '<b>Higher highs / higher lows + back to the higher low + 4H rejection + daily trend</b> wins often (about 60% of trades at a 1R target) but gives less than one trade a week on V90 (1s), so it is a good manual filter rather than a system.')}
{V('warn', 'QL dip + zones', '<b>QL dip into a 4H zone</b> was the best idea on Jan-Oct 2026 data (+85R on 1H), but on TradingView\'s 2024 and 2025 data the same rules lost money. It made money this year only. <b>QL sells</b> (the mirror) lost on V90 (1s) and V75 (1s).')}
{V('no', 'Satomi strict', '<b>Satomi\'s full top-down (daily + 4H structure, double-break order block, inducement, market-structure shift) on 15m (sniper) and 5m (scalper)</b> gives under one trade every two weeks on every pair, and loses on GBPJPY and GBPUSD. Loosened, his <b>structure-shift entry</b> is the best entry on gold: 1H, any zone, with the 4H trend, +69R since 2021.')}
{V('warn', 'OB + FVG', '<b>Order blocks followed by a fair value gap</b> were weaker entry zones than the 4H swing levels and day/week levels on most assets (worst on US Tech and AUDUSD); they helped on GBPUSD and on a few volatility indices (V100, V5).')}
{V('no', 'GBPJPY', '<b>GBPJPY: nothing holds up.</b> The best combination made +13R in five years (about $260 at $20 a trade). EURJPY, from the same family, is the pair that works.')}
</div></div>""")

H.append(f"""<div class="page">{hdr(7, 'Which confirmations add value, asset by asset')}
<p>Average result per trade across every combination that used the piece (so each piece is judged with all the others varied). Volatility indices: dollars per trade at
$20 risk on TradingView data 2024-2026, and the share of combinations with that piece that made money. Others: R per trade after costs.</p>
<table style="font-size:8.3pt"><tr><th>Confirmation</th><th class="n">Volatility (TV)</th><th class="n">Gold</th><th class="n">US Tech</th><th class="n">US SP 500</th><th class="n">EURJPY</th><th class="n">USDJPY</th><th class="n">GBPJPY</th><th class="n">EURUSD</th></tr>
<tr class="hl"><td>Engulfing</td><td class="n pos">+$0.5 · 50%</td><td class="n">-0.04</td><td class="n">-0.14</td><td class="n">-0.10</td><td class="n">-0.10</td><td class="n">-0.05</td><td class="n">-0.12</td><td class="n">-0.16</td></tr>
<tr class="hl"><td>Double bottom / top</td><td class="n pos">+$0.3 · 55%</td><td class="n">-0.04</td><td class="n">-0.15</td><td class="n">-0.06</td><td class="n">-0.11</td><td class="n">-0.10</td><td class="n">-0.20</td><td class="n">-0.11</td></tr>
<tr><td>Morning / evening star</td><td class="n pos">+$0.2 · 46%</td><td class="n">-0.05</td><td class="n pos">+0.02</td><td class="n">-0.02</td><td class="n">-0.17</td><td class="n">-0.10</td><td class="n">-0.12</td><td class="n">-0.08</td></tr>
<tr><td>Any rejection</td><td class="n">-$0.4 · 48%</td><td class="n">-0.01</td><td class="n">-0.12</td><td class="n">-0.06</td><td class="n">-0.09</td><td class="n">-0.05</td><td class="n">-0.15</td><td class="n">-0.10</td></tr>
<tr><td>Wick (WICKWALL)</td><td class="n">-$0.5 · 48%</td><td class="n">-0.02</td><td class="n">-0.12</td><td class="n">-0.07</td><td class="n">-0.08</td><td class="n">-0.05</td><td class="n">-0.16</td><td class="n">-0.09</td></tr>
<tr><td>Touch and close back</td><td class="n">-$0.7 · 34%</td><td class="n">-0.11</td><td class="n">-0.13</td><td class="n">-0.10</td><td class="n">-0.14</td><td class="n">-0.13</td><td class="n">-0.19</td><td class="n">-0.13</td></tr>
<tr><td>Pin bar</td><td class="n">-$0.8 · 45%</td><td class="n">0.00</td><td class="n">-0.11</td><td class="n">-0.06</td><td class="n">-0.13</td><td class="n">-0.06</td><td class="n">-0.15</td><td class="n">-0.05</td></tr>
<tr><td>QL dip into the zone</td><td class="n">-$0.8 · 33%</td><td class="n">-0.09</td><td class="n">-0.11</td><td class="n">-0.12</td><td class="n">-0.06</td><td class="n">-0.12</td><td class="n">-0.10</td><td class="n">-0.10</td></tr>
<tr><td>Satomi structure shift</td><td class="n">5m only, -</td><td class="n">-0.02</td><td class="n">-0.09</td><td class="n">-0.08</td><td class="n">-0.10</td><td class="n">-0.05</td><td class="n">-0.16</td><td class="n">-0.09</td></tr></table>
<div class="grid2">
<div class="card"><h3>What the averages say</h3><ul>
<li><b>Candle patterns with two or three candles</b> (engulfing, star, double bottom/top) beat single-candle signals (wick, pin) on the volatility indices.</li>
<li><b>Zones:</b> the 4H swing levels were the best zone on the volatility indices and USDJPY; Satomi's double-break order block had the best average on most forex pairs, gold and the US indices, but it gives very few trades; OB + FVG was the best only on GBPUSD.</li>
<li><b>Entry time frame:</b> 4H entries beat 1H, 15m and 5m on every asset except US Tech; the lower the time frame, the more the spread costs (5m scalps lost the most).</li>
<li><b>Exits:</b> 2R-3R with a week to work beat 1R and the next-zone target.</li></ul></div>
<div class="card"><h3>Trend filters (top-down)</h3><ul>
<li><b>Volatility indices:</b> on average the 4H structure filter (higher highs / higher lows) helped most and the daily EMA least, but the best filter differs per index: 4 of the 10 winners use none.</li>
<li><b>Gold:</b> trend matters - the 4H EMA or 4H structure filter turned gold from a loser into the best market tested.</li>
<li><b>Forex:</b> filters made little difference; the pair matters more than the filter.</li></ul></div>
</div>
</div>""")

H.append(f"""<div class="page">{hdr(7, 'Volatility indices: VOL PLAYBOOK v2 on TradingView')}
<p>Each index now gets the combination that made money in every year on TradingView with the smallest drawdown for its profit, in one script
(<span class="pill">tradingview/vol_playbook_v2.pine</span>, on your layout now). Read off the strategy's own table: $20 risk a trade, Deriv lots, after spread.</p>
<table style="font-size:8.3pt"><tr><th>Index</th><th>Setup (automatic)</th><th class="n">Trades</th><th class="n">Win %</th><th class="n">2024</th><th class="n">2025*</th><th class="n">2026</th><th class="n">Total</th><th class="n">Worst DD</th></tr>
<tr class="hl"><td>V90 (1s)</td><td>Touch at 4H swing zone · 2R week</td><td class="n">617</td><td class="n">40-42</td><td class="n pos">+$1,507</td><td class="n pos">+$1,730</td><td class="n pos">+$1,450</td><td class="n pos">+$4,687</td><td class="n">$650</td></tr>
<tr><td>V15 (1s)</td><td>Double bottom/top at day/week level · 3R week</td><td class="n">306</td><td class="n">29-40</td><td class="n pos">+$1,039</td><td class="n pos">+$186</td><td class="n pos">+$221</td><td class="n pos">+$1,446</td><td class="n">$252</td></tr>
<tr class="hl"><td>V10 (1s)</td><td>Touch at 4H swing zone + daily EMA · 1R week</td><td class="n">172</td><td class="n">58-62</td><td class="n">-</td><td class="n pos">+$512</td><td class="n pos">+$424</td><td class="n pos">+$935</td><td class="n">$183</td></tr>
<tr><td>V25 (1s)</td><td>Double bottom/top at 4H swing zone · 2R day +BE</td><td class="n">~190</td><td class="n">37-42</td><td class="n">-</td><td class="n pos">+$669</td><td class="n pos">+$250</td><td class="n pos">+$919</td><td class="n">$292</td></tr>
<tr><td>V25</td><td>VTR trend rider · 2R day</td><td class="n">218</td><td class="n">48-53</td><td class="n">-</td><td class="n pos">+$518</td><td class="n pos">+$401</td><td class="n pos">+$918</td><td class="n">$161</td></tr>
<tr><td>V75</td><td>Double bottom/top at day/week level · 3R day</td><td class="n">225</td><td class="n">47-50</td><td class="n">-</td><td class="n pos">+$620</td><td class="n pos">+$262</td><td class="n pos">+$882</td><td class="n">$257</td></tr>
<tr><td>V10</td><td>Any rejection, all zones + daily structure · 3R day</td><td class="n">225</td><td class="n">42-47</td><td class="n">-</td><td class="n pos">+$614</td><td class="n pos">+$250</td><td class="n pos">+$864</td><td class="n">$190</td></tr>
<tr><td>V150 (1s)</td><td>VTR trend rider · 1R week</td><td class="n">195</td><td class="n">53-57</td><td class="n">-</td><td class="n pos">+$356</td><td class="n pos">+$365</td><td class="n pos">+$720</td><td class="n">$178</td></tr>
<tr class="hl"><td>V100</td><td>QL dip at OB+FVG + daily EMA · 1R day</td><td class="n">89</td><td class="n">60</td><td class="n">-</td><td class="n pos">+$553</td><td class="n pos">+$146</td><td class="n pos">+$699</td><td class="n">$189</td></tr>
<tr><td>V100 (1s)</td><td>Wick, all zones + daily EMA · 1.5R week</td><td class="n">191</td><td class="n">46-48</td><td class="n">-</td><td class="n pos">+$213</td><td class="n pos">+$479</td><td class="n pos">+$692</td><td class="n">$488</td></tr>
<tr><td>V50</td><td>Pin bar at day/week level · 2R day +BE</td><td class="n">201</td><td class="n">32-35</td><td class="n">-</td><td class="n pos">+$157</td><td class="n pos">+$430</td><td class="n pos">+$588</td><td class="n">$205</td></tr>
<tr><td>V75 (1s)</td><td>VTR trend rider · 3R day +BE</td><td class="n">222</td><td class="n">41-43</td><td class="n">-</td><td class="n pos">+$134</td><td class="n pos">+$158</td><td class="n pos">+$291</td><td class="n">$294</td></tr>
<tr><td>V50 (1s)</td><td>Any rejection, all zones + 4H structure · 1.5R week</td><td class="n">218</td><td class="n">42-45</td><td class="n">-</td><td class="n pos">+$62</td><td class="n pos">+$224</td><td class="n pos">+$286</td><td class="n">$183</td></tr></table>
<p class="cap">* 2025 from March on most indices. Highlighted: the steadiest. Not recommended: V30 (1s) (2025 lost with every setup), V250 (1s). Too new on TradingView (July 2026), paper-trade
first: V5, V5 (1s), V15, V30, V90 - the script marks them in orange. Trades a week: V90 (1s) 4, most others 2-2.5, V100 1.</p>
</div>""")
H.append(f"""<div class="page">{hdr(7, 'VOL PLAYBOOK v2 on your chart')}
<div class="fig">{img('img/tv2_v90_1s.jpg', '100%')}</div>
<p class="cap">V90 (1s): green/red boxes are the unbroken 4H swing levels (the higher lows and lower highs), BUY/SELL where a 4H candle touches one and closes back,
each trade with its lots ("ZONE BUY|0.1") and result (TP, SL or time). The table shows the setup it picked and the result by year.</p>
<div class="fig">{img('img/tv2_v10_1s.jpg', '100%')}</div>
<p class="cap">V10 (1s): the same zones with the daily-trend filter - only buys while the daily close is above its EMA20 - and a 1R target: 58-62% of trades win.
The green bands marked OB+FVG are order blocks followed by a fair value gap, drawn for reference.</p>
<div class="note"><b>Using it:</b> leave Setup on "Auto"; it reads the index on the chart and uses its tested combination. To try your own mix, switch Setup to
"Zone setup (manual)" and pick the zone, confirmation, trend filter and exit - the table updates with that mix's result by year.</div>
</div>""")

H.append(f"""<div class="page">{hdr(7, 'Forex, gold and the US indices: the best combination per asset')}
<table style="font-size:8.2pt"><tr><th>Asset</th><th>Best combination (positive in both halves and every year)</th><th class="n">Trades/wk</th><th class="n">Win %</th><th class="n">Total</th><th class="n">At $20/trade</th><th class="n">Worst DD</th><th class="n">2022 · 23 · 24 · 25 · 26 (R)</th></tr>
<tr class="hl"><td>Gold</td><td>1H Satomi structure shift at any zone, 4H EMA trend · 3R, week, BE +1R</td><td class="n">2.2</td><td class="n">21</td><td class="n pos">+69R</td><td class="n pos">+$1,388</td><td class="n">17R</td><td class="n">7 · 7 · 5 · 37 · 18</td></tr>
<tr class="hl"><td>EURJPY</td><td>4H wick at day/week level · 3R, week, BE +1R</td><td class="n">2.4</td><td class="n">23</td><td class="n pos">+107R</td><td class="n pos">+$2,142</td><td class="n">22R</td><td class="n">34 · 1 · 34 · 15 · 17</td></tr>
<tr><td>USDJPY</td><td>4H touch at 4H swing zone · 2R, week, BE +1R</td><td class="n">2.8</td><td class="n">29</td><td class="n pos">+43R</td><td class="n pos">+$856</td><td class="n">20R</td><td class="n">17 · 3 · 5 · 11 · 1</td></tr>
<tr><td>EURUSD</td><td>4H double bottom/top at any zone · 2R, day</td><td class="n">2.4</td><td class="n">43</td><td class="n pos">+32R</td><td class="n pos">+$646</td><td class="n">16R</td><td class="n">1 · 7 · 1 · 3 · 10</td></tr>
<tr><td>GBPUSD</td><td>15m QL dip at OB+FVG · 2R, week, BE +1R</td><td class="n">1.8</td><td class="n">28</td><td class="n pos">+35R</td><td class="n pos">+$694</td><td class="n">14R</td><td class="n">11 · 0 · 4 · 10 · 3</td></tr>
<tr><td>US Tech 100</td><td>15m QL dip at Satomi order block · 3R, day, BE +1R</td><td class="n">1.6</td><td class="n">34</td><td class="n pos">+29R</td><td class="n pos">+$578</td><td class="n">10R</td><td class="n">- · - · 7 · 14 · 8</td></tr>
<tr><td>US SP 500</td><td>4H touch at any zone, daily EMA + 4H structure · 3R, week, BE</td><td class="n">2.7</td><td class="n">20</td><td class="n pos">+24R</td><td class="n pos">+$474</td><td class="n">15R</td><td class="n">- · - · 18 · 4 · 2</td></tr>
<tr><td>AUDUSD</td><td>4H double bottom/top at any zone, daily EMA · 2R, week</td><td class="n">1.1</td><td class="n">38</td><td class="n">+23R</td><td class="n">+$452</td><td class="n">17R</td><td class="n">5 · 3 · 3 · 4 · 1</td></tr>
<tr><td>GBPJPY</td><td>Best found: 4H QL dip at Satomi order block · 3R, day, BE</td><td class="n">1.1</td><td class="n">35</td><td class="n">+13R</td><td class="n">+$264</td><td class="n">11R</td><td class="n">2 · 6 · 2 · 4 · 3</td></tr></table>
<p class="cap">Oct 2021 - Sep 2026 (US indices from Jan 2024), after spread and slippage, stop and target in the same 5-minute bar counted as the stop. Win rates are low because the targets are 2-3R.</p>
<div class="grid2">
<div class="card"><h3>Satomi top-down, sniper and scalper, per asset</h3><ul>
<li><b>Sniper</b> (daily + 4H structure, 4H double-break order block, 15m structure shift): 0.04-0.12 trades a week per pair. Results over five years: EURJPY +12R, AUDUSD +6R, gold +1.5R, GBPJPY -4R, EURUSD -4R, GBPUSD -11R.</li>
<li><b>Scalper</b> (same, 5m entry): 0.1-0.4 a week; GBPJPY -35R, GBPUSD -16R, EURJPY +11R; on V90 (1s) -8R.</li>
<li>The full checklist is too strict to give 2-3 trades a week anywhere. His structure-shift entry on its own, on 1H, is what works (gold, table above).</li></ul></div>
<div class="card"><h3>QL dip-buy with sells added (V90 (1s), live rules)</h3><ul>
<li>Jan-Oct 2026, NY-session bars: buys with a 20-session average made +42% at 1x size (18 trades, 83% wins); the mirrored sells made +3% (21 trades), and lost with the 50-session average (-3%).</li>
<li>Less than one trade a week either way. Moved onto 4H zones it trades more, but on TradingView it lost in 2024 and 2025: keep QL as the buy-only daily strategy it is.</li></ul></div>
</div>
</div>""")

# ── feature ──────────────────────────────────────────────────────────────────
H.append(f"""<div class="page">{hdr(8, 'Built: tap-to-trade from your notifications')}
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
It is wired to WICKWALL on gold and US Tech now. Adding the VOL PLAYBOOK signals (section 6) as alerts with a Trade button is the natural next step once you have watched them on demo.</div>
<h3>Next, in the order you asked</h3>
<div class="rule"><span class="num">1</span><span><b>Deploy tap-to-trade to demo</b>, then live after a week of alerts working on your phone and Telegram.</span></div>
<div class="rule"><span class="num">2</span><span><b>Forward test</b> the US Tech Smart exit and the gold IB-inside-IB break on demo for 4-6 weeks; compare to the backtest each Friday.</span></div>
<div class="rule"><span class="num">3</span><span><b>H4 / H1 / M15 zone display</b> (from your instruction document): show only the zone types that tested well, with one colour per timeframe, and remove zones once they break.</span></div>
<div class="rule"><span class="num">4</span><span><b>Research API and daily briefing</b> (your second message): an API on the server so I can run backtests, read the journal and database, and send you per-strategy briefings with no laptop needed, plus an early briefing every day on Telegram and the site covering news by session (Asia, London, New York), holidays and thin liquidity, bias, key levels, and the zones most likely to reverse or continue for each strategy.</span></div>
</div>""")

# ── method ───────────────────────────────────────────────────────────────────
H.append(f"""<div class="page">{hdr(9, 'How the testing was done')}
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
<div class="card"><h3>Volatility indices and Crash/Boom</h3><ul>
<li>Volatility indices: 4,032 combinations per index run on TradingView's own DERIV history (2024 / Mar 2025 - 18 Dec 2026) in the browser, then the chosen one re-run in the real TradingView strategy. A setup counts only if <b>every year</b> tested was profitable.</li>
<li>Crash/Boom: stops hit by a spike fill where the spike ends, not at the stop.</li>
</ul></div>
</div>
<h3>Where the code and results are</h3>
<table style="font-size:8.3pt"><tr><th>What</th><th>Where (branch feat/tap-to-trade)</th></tr>
<tr><td>WICKWALL on forex; gold / US Tech exit study; costs; wider stops</td><td>research/wickwall_fx/run_fx.py, run_v2_exits.py, gross.py, widestop.py</td></tr>
<tr><td>Video rules; 4H rejection; SLP / MT; initial balance</td><td>research/videos/NOTES-2026-12-18.md; research/r2612/ww4h.py, slp.py, run_slp2.py, ib_stats.py</td></tr>
<tr><td>VOL PLAYBOOK v1/v2 (TradingView), settings and combination tests</td><td>tradingview/vol_playbook_v2.pine, vol_playbook_4h.pine, lab_4h_combos_test.pine; results research/r2612/out/tv_grid.txt, out/lab/tv_lab4.txt</td></tr>
<tr><td>Component lab (every piece and combination, all assets)</td><td>research/r2612/lab.py, labeval.py, labpick.py; results out/lab/</td></tr>
<tr><td>Volatility indices in Python (dollars, Deriv lots); direction; Crash/Boom</td><td>research/r2612/syn_strats.py, syn_pick.py, direction.py, crashboom.py</td></tr>
<tr><td>Tap-to-trade</td><td>backend/wickwall/tickets.py, tg_trade.py; frontend/src/components/manual/TradeTicket.jsx; tests/test_wickwall_tickets.py</td></tr></table>
<h3>Limits worth knowing</h3>
<ul class="small">
<li>Volatility index results cover 10-22 months on TradingView; they show what the rules did, not a promise of what they will do. Run the playbook on demo for a few weeks and compare it with the table each Friday.</li>
<li>Gold: the shipped WICKWALL rules were negative before 2026 on this data set (it ends in September); re-run on the server's newest data before changing size.</li>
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
