# SMC zoning videos on V100 / V100 (1s) / V90 / V90 (1s) — Dec 2026

Data: MT5 5-minute bars, Jan 1 – Oct 1 2026 locally (`data/deriv_new`), then Oct 1 – Dec 19 2026 pulled on the
server as an untouched holdout (MT5 keeps 99,999 M5 bars, so nothing before Jan 2026). Costs = measured round-trip
spread per index. One trade at a time per index. R after costs.

## Video 1 — SammybrainFx "V100 sniper entry" (v1.py)
1H BOS/CHoCH → POI = order block (+FVG) of the breaking leg → tap → 5m CHoCH → limit at the 5m OB → SL beyond it
→ TP the previous 1H high/low.

| Exact rules | Jan–Sep trades / win / R | Oct–Dec 19 holdout |
|---|---|---|
| V100 (1s) | 83 / 12.0% / −33.7R | 14 / 7% / −8.6R |
| V100 | 91 / 16.5% / −18.7R | 30 / 13% / −9.4R |
| V90 (1s) | 86 / 18.6% / −17.5R | 30 / 27% / +15.3R |
| V90 | 69 / 10.1% / −35.0R | 17 / 18% / +2.1R |

Best tuned version (grid of ~1,150 variants; chosen on Jan–May, checked on Jun–Sep): entry at the 5m OB middle,
SL beyond the 1H zone, TP 1R, swings 3 (1H) / 2 (5m).

| Tuned | Jan–Sep | Oct–Dec 19 holdout |
|---|---|---|
| V100 (1s) | 119 / 57.1% / +14.0R | 23 / 30.4% / −9.5R |
| V100 | 122 / 56.6% / +12.9R | 28 / 42.9% / −4.8R |
| V90 (1s) | 109 / 60.6% / +20.8R | 29 / 51.7% / +0.7R |
| V90 | 97 / 50.5% / −1.1R | 19 / 31.6% / −7.4R |

The in-sample +46.6R became −21.0R on the holdout: no edge that survives new data.

## Video 2 — Hanre Retief "V75 masterclass" (v2.py), 468 variants
- Part B exact (15m leg, Fib 50–91 unretested OB/FVG, 5m sweep + change of structure, OB/FVG entry, SL under the
  sweep, TP previous high): 974 trades, 28% won, −77R over the four indices (Jan–Sep).
- Part A exact (5m only, limit at the OB/FVG in 50–91, SL beyond the leg, TP the leg extreme): 9,324 trades, 50%,
  −646R. With the M/W / change-of-structure confirmation: 2,278 trades, 69% won, −99R.
- No variant was positive on all four indices; the best (+5R) had 47 trades.

## What went live
`backend/wickwall/smc.py` (SMC ZONES in Manual Trading): the video-1 zones and the 5m confirmation as a map and
alerts for discretionary entries, with the tuned exits shown as reference. `tests/test_wickwall_smc.py` checks it
reproduces v1.py's trades exactly.
