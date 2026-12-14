// How to mark a zone: the method, kept next to where zones are drawn. Built from what the WICKWALL backtest found
// (zones price already turned from, and levels retested and rejected 2+ times, make money; first-reaction-only zones
// lose) and from 14 Dec 2026, when the tight intraday zones Chris drew on gold worked and US Tech had none near price.
import { muted } from './common';

const STEPS = [
  ['Start on 1H / 4H, last 5 trading days', 'Find where price turned hard: a swing high or low followed by a fast move away of several 15m candles. That turn is where big orders sat.'],
  ['Draw it thin', 'From the wick tips to the edge of the candle bodies at the turn. No thicker than about one 15m ATR (the order panel shows the ATR next to the stop). If it is wider, keep the part where the wicks bunch up.'],
  ['Prefer levels hit and rejected twice or more', 'A level price came back to and was rejected from again (15m or 1H) is the strongest kind. Tested: these make money; zones that only reacted once lose. The "15m retest zones" switch shows candidates.'],
  ['Add the fixed levels', 'Previous day high and low, previous week high and low, and for gold the Asian session high and low.'],
  ['Remove broken zones', 'Once a 15m candle closes through a zone and the next one holds beyond it, delete it. A broken sell zone only becomes a buy zone after price comes back to it from above and holds.'],
  ['Before each session: 2 above, 2 below', 'Keep only the two nearest zones above price and the two below, on every market you will trade, with one line on why each matters. No zone near price = no trade.'],
  ['Trade only the zone\'s side', 'Sell at a sell zone from below, buy at a buy zone from above. Never sell under your own buy zone or buy into your own sell zone: that is trading through your map.'],
];

export default function ZoneMethod() {
  return (
    <details style={{ marginTop: 10 }}>
      <summary style={{ cursor: 'pointer', fontWeight: 700, fontSize: 13.5 }}>How to mark zones (the method)</summary>
      <ol style={{ margin: '8px 0 0 18px', padding: 0, fontSize: 13, lineHeight: 1.5 }}>
        {STEPS.map(([t, d]) => <li key={t} style={{ marginBottom: 6 }}><b>{t}.</b> <span style={muted}>{d}</span></li>)}
      </ol>
    </details>
  );
}
