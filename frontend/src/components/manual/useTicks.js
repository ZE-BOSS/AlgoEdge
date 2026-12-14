// Live prices for a chart: one WebSocket to the active server's /api/wickwall/ticks, every price change as it
// happens (like MT5). Reconnects by itself (1 s, 2 s, 4 s ... 15 s); a dropped line shows as "not live" on the chart.
import { useEffect, useRef, useState } from 'react';
import { getBackendUrl, getToken } from '../../services/api';
import { activeServer, activeServerId, getServerToken } from '../../services/servers';

export function tickUrl(symbol) {
  const base = (activeServer()?.baseUrl || getBackendUrl()).replace(/^http/, 'ws').replace(/\/$/, '');
  const token = getServerToken(activeServerId()) || getToken() || '';
  return `${base}/api/wickwall/ticks?symbol=${encodeURIComponent(symbol)}&token=${encodeURIComponent(token)}`;
}

// onTick(msg) gets {bid, ask, t, time, offset}; returns {live, last} (last = the newest message, ≤ 2 updates a second)
export default function useTicks(symbol, onTick, enabled = true) {
  const cb = useRef(onTick);
  const [state, setState] = useState({ live: false, last: null, none: null });
  useEffect(() => { cb.current = onTick; }, [onTick]);

  useEffect(() => {
    if (!enabled || !symbol) return undefined;
    let ws = null;
    let stop = false;
    let retry = 1000;
    let timer = null;
    let shown = 0;
    let lastMsg = null;
    let pending = null;
    let lastAt = 0;
    const watch = setInterval(() => { if (lastAt && Date.now() - lastAt > 12000) setState((s) => (s.live ? { ...s, live: false } : s)); }, 3000);
    const flush = () => { pending = null; shown = Date.now(); setState({ live: true, last: lastMsg, none: null }); };
    const open = () => {
      if (stop) return;
      try { ws = new WebSocket(tickUrl(symbol)); } catch { timer = setTimeout(open, retry); return; }
      ws.onopen = () => { retry = 1000; };
      ws.onmessage = (ev) => {
        let m;
        try { m = JSON.parse(ev.data); } catch { return; }
        lastAt = Date.now();
        if (m.type === 'none') { stop = true; setState({ live: false, last: null, none: m.reason }); return; }
        if (m.type !== 'tick' || m.bid == null) return;
        lastMsg = m;
        cb.current?.(m);
        if (Date.now() - shown > 500) flush();
        else if (!pending) pending = setTimeout(flush, 500);
      };
      ws.onclose = () => {
        setState((s) => ({ ...s, live: false }));
        if (stop) return;
        timer = setTimeout(open, retry);
        retry = Math.min(retry * 2, 15000);
      };
      ws.onerror = () => { try { ws.close(); } catch { /* closing */ } };
    };
    open();
    return () => {
      stop = true;
      clearTimeout(timer);
      clearTimeout(pending);
      clearInterval(watch);
      if (ws) { ws.onclose = null; try { ws.close(); } catch { /* gone */ } }
      setState({ live: false, last: null, none: null });
    };
  }, [symbol, enabled]);
  return state;
}
