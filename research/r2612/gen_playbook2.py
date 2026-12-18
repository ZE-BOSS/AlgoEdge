"""Build tradingview/vol_playbook_v2.pine from the LAB 4H context code (tradingview/_lab_template.pine) and the
playbook tail (tradingview/_playbook2_tail.pine), with the per-index presets chosen from the TradingView lab."""
import json, sys, os
TV = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'tradingview')
tpl = open(os.path.join(TV, '_lab_template.pine')).read()
a = tpl.index('riskUsd = input.float'); b = tpl.index('// ---- the combinations ----')
ctx = tpl[a:b]
tail = open(os.path.join(TV, '_playbook2_tail.pine')).read()
P = json.load(open(sys.argv[1]))          # {ticker: [engine, trig, zone, filt, tp, hold, be, grade]}
pres = '\n'.join(f'        "{k}" => array.from(' + ', '.join(f'{float(x)}' for x in v) + ')' for k, v in P.items())
tail = tail.replace('__PRESETS__', pres)
head = '''// This Pine Script® code is subject to the terms of the Mozilla Public License 2.0 at https://mozilla.org/MPL/2.0/
// VOL PLAYBOOK v2 (AlgoEdge, Dec 2026) - the DERIV volatility indices on the 4-hour chart.
// Every strategy was taken apart into its pieces and each combination was run on TradingView's own history
// (2024 / 2025 to Dec 2026, Deriv lots, after spread and swap). "Auto" uses, for the index on the chart, the
// combination that made money in every year tested with the smallest drawdown for its profit:
//   ZONE-4H: a zone (4H swing highs/lows = the higher lows / lower highs of the trend, previous day/week high-low,
//            or a 4H order block followed by a fair value gap), a confirmation on the 4H candle (touch and close back,
//            wick, pin bar, engulfing, morning/evening star, double bottom/top, or the QL dip into the zone) and
//            optionally a trend filter (daily EMA20, daily or 4H structure = higher highs/lows, 4H EMA20/50).
//   VTR-4H:  the trend rider - in an UP direction buy the pullback to EMA20, in a DOWN direction sell the rally.
// Entry at the candle close, stop beyond the candle / zone + 0.1 ATR (0.3-3 ATR), target in R or the next zone,
// out after a day (6 candles) or a week (30), optional breakeven at +1R. Size: Deriv lots risking "Risk per trade".
// Areas to watch, not certainties: past results do not promise future ones.
//@version=6
strategy("VOL PLAYBOOK v2 · 4H", shorttitle="VOL PLAYBOOK v2", overlay=true, initial_capital=100000, currency=currency.USD,
     process_orders_on_close=true, max_boxes_count=80, max_labels_count=500, pyramiding=0, margin_long=0.1, margin_short=0.1)
modeIn  = input.string("Auto: tested setup for this index", "Setup", options=["Auto: tested setup for this index", "Zone setup (manual)", "VTR-4H trend rider (manual)"])
trigIn  = input.string("touch", "Manual: confirmation", options=["touch", "wick", "pin", "engulf", "star", "double bottom/top", "any rejection", "QL dip"])
zoneIn  = input.string("4H swing highs/lows", "Manual: zone", options=["4H swing highs/lows", "day/week high-low", "order block + FVG", "all zones"])
trendIn = input.string("none", "Manual: trend filter", options=["none", "daily EMA20", "daily structure", "4H structure", "4H EMA20/50", "daily + 4H structure", "daily EMA + 4H structure"])
tpModeIn = input.string("R multiple", "Manual: target", options=["R multiple", "Next zone"])
tpRIn   = input.float(2.0, "Manual: target, R multiple", minval=0.25, step=0.25)
holdIn  = input.string("Week (30 bars)", "Manual: hold at most", options=["Day (6 bars)", "Week (30 bars)"])
beIn    = input.bool(false, "Manual: breakeven at +1R")
showZ   = input.bool(true, "Draw zones")
showDW  = input.bool(true, "Draw day / week levels")
showDir = input.bool(true, "Show direction (EMAs, background, change labels)")
'''
src = head + ctx + tail
src = src.replace('trigNames = array.from("touch", "wick", "pin bar"', 'trigNames = array.from("touch", "wick", "pin bar"')
src = src.replace('array.indexof(array.from("touch", "wick", "pin", "engulf", "star", "double bottom/top", "any rejection", "QL dip"), trigIn)',
                  'array.indexof(array.from("touch", "wick", "pin", "engulf", "star", "double bottom/top", "any rejection", "QL dip"), trigIn)')
open(os.path.join(TV, 'vol_playbook_v2.pine'), 'w').write(src)
print(len(src))
