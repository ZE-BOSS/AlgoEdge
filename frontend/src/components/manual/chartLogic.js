// The chart's update rules, apart from the component so they can be tested on their own.
export const PERIOD = { M5: 300, M15: 900, H1: 3600, H4: 14400, D1: 86400 };

// Which candle a tick belongs to, and the candle after it. Pure: tested on its own.
export function applyTick(last, msg, period) {
  if (!last || msg?.bid == null || !period) return null;
  const px = +msg.bid;
  const t = Math.floor(+msg.t / period) * period;
  if (t < last.time) return null;                         // an older candle: the tail fetch owns those
  if (t === last.time) return { ...last, high: Math.max(last.high, px), low: Math.min(last.low, px), close: px };
  if (t - last.time > period * 3 * 24 * 7) return null;   // a clock that cannot be right
  return { time: t, open: px, high: px, low: px, close: px };
}

// What to do with new bars given what the chart shows: 'reset' (new market), 'prepend' (older history added; shift
// the view by `added`), 'reload' (a different window), or 'tail' (only the newest candles changed).
export function planUpdate(shown, viewKey, bars) {
  if (!bars.length) return { kind: 'reset' };
  if (!shown || shown.key !== viewKey || !shown.first) return { kind: 'reset' };
  const first = bars[0].time;
  // same start, or a refetch whose window slid forward: the older candles are already on the chart
  if (first >= shown.first && bars[bars.length - 1].time >= (shown.lastTime ?? 0) - 86400 * 7) return { kind: 'tail' };
  if (first < shown.first) {
    const at = bars.findIndex((b) => b.time === shown.first);
    if (at > 0) return { kind: 'prepend', added: at };
  }
  return { kind: 'reload' };
}
