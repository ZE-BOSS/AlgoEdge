// The Manual Trading chart: candles with the zone map, live tick by tick.
//
// Keeping your place: the chart never moves on its own once it is showing a market. The tail of new candles (every
// 15 s) and every tick only change the newest candles (series.update), and the zones, levels and marks are redrawn
// on top without touching the view. Only two things reload all the candles: older history arriving when you scroll
// to the left edge (the view is shifted by exactly the bars added, so what you were looking at stays put), and a new
// market or timeframe (which opens at the latest candles).
//
// Draw mode: drag a box on the chart and it becomes a draft zone (save it in Zones).
import { useCallback, useEffect, useRef, useState } from 'react';
import { createChart, CandlestickSeries, createSeriesMarkers } from 'lightweight-charts';
import { RectanglePrimitive } from '../CustomChartPrimitives';
import { flowIsBull, flowMarkText } from './flowMarks';
import useTicks from './useTicks';
import { AMBER, GREEN, RED } from './common';
import { PERIOD, applyTick, planUpdate } from './chartLogic';
import { getPref, setPref } from './prefs';

export default function ZoneChart({ data, symbol, tf, digits, showRejected, onPick, levels, drawMode, onDrawn, drafts, flow,
  showFlow, session, onChartReady, onNearLeftEdge, viewKey, live = true, onLive, height = 520 }) {
  const el = useRef(null);
  const chartRef = useRef(null);
  const seriesRef = useRef(null);
  const markersRef = useRef(null);
  const decor = useRef({ prims: [], lines: [] });
  const pickRef = useRef(onPick);
  const edgeRef = useRef(onNearLeftEdge);
  const shown = useRef(null);            // {key, first, lastTime}
  const lastBar = useRef(null);          // the newest candle on the chart (ticks build on it)
  const tickAt = useRef(0);
  const [drag, setDrag] = useState(null);
  const zoomSaved = useRef(null);
  const zoomTimer = useRef(null);
  const tfRef = useRef(tf);
  useEffect(() => { tfRef.current = tf; zoomSaved.current = getPref(`zoom:${tf}`) ?? null; }, [tf]);
  const [atLatest, setAtLatest] = useState(true);
  useEffect(() => { pickRef.current = onPick; }, [onPick]);
  useEffect(() => { edgeRef.current = onNearLeftEdge; }, [onNearLeftEdge]);

  useEffect(() => {
    const chart = createChart(el.current, {
      height,
      layout: { background: { color: 'transparent' }, textColor: '#9aa4b2', fontSize: 11, attributionLogo: false },
      grid: { vertLines: { color: 'rgba(148,163,184,0.07)' }, horzLines: { color: 'rgba(148,163,184,0.07)' } },
      rightPriceScale: { borderColor: 'rgba(148,163,184,0.2)' },
      timeScale: { borderColor: 'rgba(148,163,184,0.2)', timeVisible: true, secondsVisible: false, shiftVisibleRangeOnNewBar: true },
      crosshair: { mode: 0 },
    });
    const series = chart.addSeries(CandlestickSeries, { upColor: GREEN, downColor: RED, borderVisible: false, wickUpColor: GREEN, wickDownColor: RED });
    chartRef.current = chart;
    seriesRef.current = series;
    markersRef.current = createSeriesMarkers(series, []);
    chart.subscribeClick((p) => {
      if (!p.point || !pickRef.current) return;
      const price = series.coordinateToPrice(p.point.y);
      if (price != null) pickRef.current(price);
    });
    chart.timeScale().subscribeVisibleLogicalRangeChange((r) => {
      if (!r) return;
      if (r.from < 25) edgeRef.current?.();
      const n = series.data().length;
      setAtLatest(r.to >= n - 2);
      const bs = Math.round(chart.timeScale().options().barSpacing * 100) / 100;
      if (shown.current?.key && bs !== zoomSaved.current) {                         // keep your zoom (saved once you stop)
        zoomSaved.current = bs;
        clearTimeout(zoomTimer.current);
        const k = `zoom:${tfRef.current}`;
        zoomTimer.current = setTimeout(() => setPref(k, bs), 800);
      }
    });
    const ro = new ResizeObserver(() => el.current && chart.applyOptions({ width: el.current.clientWidth }));
    ro.observe(el.current);
    onChartReady?.(chart);
    return () => { ro.disconnect(); onChartReady?.(null); chart.remove(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => { chartRef.current?.applyOptions({ height }); }, [height]);

  useEffect(() => {
    seriesRef.current?.applyOptions({ priceFormat: { type: 'price', precision: digits, minMove: 1 / 10 ** digits } });
  }, [digits]);

  // ── candles ────────────────────────────────────────────────────────────
  useEffect(() => {
    const series = seriesRef.current;
    const ts = chartRef.current?.timeScale();
    if (!series || !ts || !data) return;
    const bars = data.bars || [];
    const plan = planUpdate(shown.current, viewKey, bars);
    const ticking = Date.now() - tickAt.current < 5000;
    if (plan.kind === 'tail') {
      const lastT = shown.current.lastTime;
      const from = Math.max(0, bars.length - 400);
      for (let i = from; i < bars.length; i += 1) {
        const b = bars[i];
        if (b.time < lastT - 3 * (PERIOD[tf] || 900)) continue;
        const cur = lastBar.current;
        try {
          if (cur && b.time === cur.time && ticking) {
            // the live candle: the ticks are newer than this fetch; keep their close, widen the range
            const merged = { ...cur, high: Math.max(cur.high, b.high), low: Math.min(cur.low, b.low) };
            series.update(merged);
            lastBar.current = merged;
          } else if (!cur || b.time >= cur.time) {
            series.update(b);
            lastBar.current = b;
          } else {
            series.update(b, true);                       // finalise an earlier candle in place
          }
        } catch {
          plan.kind = 'reload';                           // a candle the chart cannot place: reload, keeping the view
          break;
        }
      }
      if (plan.kind === 'tail') {
        // a tick-built candle newer than anything the server has: keep it (it is the forming candle)
        shown.current = { ...shown.current, lastTime: Math.max(bars[bars.length - 1].time, lastBar.current?.time || 0) };
      }
    }
    if (plan.kind !== 'tail') {
      const lr = ts.getVisibleLogicalRange();
      const tr = ts.getVisibleRange();
      series.setData(bars);
      if (plan.kind === 'prepend' && lr) ts.setVisibleLogicalRange({ from: lr.from + plan.added, to: lr.to + plan.added });
      else if (plan.kind === 'reload' && tr) { try { ts.setVisibleRange(tr); } catch { /* outside the data */ } }
      else if (plan.kind === 'reset' && bars.length) {
        const bs = getPref(`zoom:${tf}`);                                           // your zoom for this timeframe
        if (bs > 0.5 && bs < 100) ts.applyOptions({ barSpacing: bs });
        ts.scrollToPosition(0, false);                                              // a new market opens at the latest candle
      }
      shown.current = bars.length ? { key: viewKey, first: bars[0].time, lastTime: bars[bars.length - 1].time } : { key: viewKey };
      lastBar.current = bars.length ? bars[bars.length - 1] : null;
    }
  }, [data, viewKey, tf]);

  // ── ticks ──────────────────────────────────────────────────────────────
  const onTick = useCallback((m) => {
    const series = seriesRef.current;
    const next = applyTick(lastBar.current, m, PERIOD[tf]);
    if (!series || !next) return;
    try {
      series.update(next);
      lastBar.current = next;
      tickAt.current = Date.now();
      if (shown.current && next.time > (shown.current.lastTime || 0)) {
        shown.current = { ...shown.current, lastTime: next.time };
      }
    } catch { /* the chart is between markets */ }
  }, [tf]);
  const tick = useTicks(data?.symbol || symbol, onTick, live && !!data?.symbol && data?.symbol !== 'USDX');
  useEffect(() => { onLive?.(tick); }, [tick, onLive]);

  // ── zones, levels and marks (drawn over the candles; never moves the view) ──
  useEffect(() => {
    const series = seriesRef.current;
    if (!series || !data) return;
    for (const p of decor.current.prims) { try { series.detachPrimitive(p); } catch { /* gone */ } }
    for (const l of decor.current.lines) { try { series.removePriceLine(l); } catch { /* gone */ } }
    decor.current = { prims: [], lines: [] };
    const bars = data.bars || [];
    if (!bars.length) { markersRef.current?.setMarkers([]); return; }
    const times = bars.map((b) => b.time);
    const snapT = (t) => { const i = times.findIndex((x) => x >= t); return i < 0 ? times[times.length - 1] : times[i]; };
    const box = (z, fill, border, label) => {
      const p = new RectanglePrimitive({ time: snapT(Math.max(z.born || times[0], times[0])), price: z.top }, { time: null, price: z.bottom }, fill,
        { borderColor: border, label, labelColor: border });
      series.attachPrimitive(p);
      decor.current.prims.push(p);
    };
    // the 5 nearest zones above and below price (all of them are in the Zones table)
    const last = bars[bars.length - 1].close;
    const zs = (data.zones || []).filter((z) => showRejected || z.review !== 'rejected');
    const above = zs.filter((z) => z.bottom > last).sort((a, b) => a.bottom - b.bottom).slice(0, 5);
    const below = zs.filter((z) => z.top < last).sort((a, b) => b.top - a.top).slice(0, 5);
    const inside = zs.filter((z) => z.bottom <= last && z.top >= last);
    [...inside, ...above, ...below].forEach((z) => {
      if (z.review === 'edited') return;
      const sell = z.side === 'SELL';
      const rej = z.review === 'rejected';
      box(z, rej ? 'rgba(148,163,184,0.08)' : sell ? 'rgba(239,68,68,0.13)' : 'rgba(34,197,94,0.13)',
        rej ? 'rgba(148,163,184,0.4)' : sell ? 'rgba(239,68,68,0.55)' : 'rgba(34,197,94,0.55)',
        `${z.side} · ${z.method_label}${z.review === 'accepted' ? ' ✓' : rej ? ' (rejected)' : ''}`);
    });
    (data.my_zones || []).filter((z) => z.status === 'active' && !z.auto_id).forEach((z) =>
      box({ ...z, born: z.start_time || 0 }, 'rgba(59,130,246,0.16)', 'rgba(59,130,246,0.75)', `YOUR ${z.side} ZONE${z.note ? ` · ${z.note.slice(0, 30)}` : ''}`));
    (data.my_zones || []).filter((z) => z.status === 'active' && z.auto_id).forEach((z) =>
      box({ ...z, born: 0 }, 'rgba(59,130,246,0.12)', 'rgba(59,130,246,0.6)', `${z.side} · corrected/accepted`));
    (drafts || []).forEach((z) =>
      box({ ...z, born: z.start_time || 0 }, 'rgba(245,158,11,0.16)', 'rgba(245,158,11,0.85)', `DRAFT ${z.side} · save it under Zones`));
    const line = (price, color, title, style = 0) => {
      if (price == null) return;
      decor.current.lines.push(series.createPriceLine({ price: +price, color, lineWidth: 1, lineStyle: style, axisLabelVisible: true, title }));
    };
    (data.lines || []).forEach((l) => line(l.price, l.color || '#94a3b8', l.title, l.style ?? 0));
    const pbOpen = data.playbook?.open;
    if (pbOpen) {
      line(pbOpen.stop, 'rgba(239,68,68,0.65)', 'setup SL', 1);
      line(pbOpen.tgt, 'rgba(34,197,94,0.65)', 'setup TP', 1);
    }
    (data.positions || []).forEach((p) => {
      line(p.entry, '#e2e8f0', `${p.side} ${p.lots}`, 2);
      if (p.sl) line(p.sl, RED, 'SL');
      if (p.tp) line(p.tp, GREEN, 'TP');
    });
    if (levels?.ok) {
      line(levels.sl, 'rgba(239,68,68,0.7)', 'plan SL', 1);
      const legs = levels.plan?.legs;
      if (legs?.length) legs.forEach((x, i) => line(x.tp, i === legs.length - 1 ? 'rgba(34,197,94,0.7)' : 'rgba(245,158,11,0.8)', `plan ${legs.length > 1 ? `TP${i + 1}` : 'TP'}`, 1));
      else { line(levels.tp1, 'rgba(245,158,11,0.8)', 'plan TP1', 1); line(levels.tp2, 'rgba(34,197,94,0.7)', 'plan TP2', 1); }
    }
    if (showFlow && session) {
      line(session.poc, 'rgba(168,85,247,0.85)', 'POC', 2);
      line(session.vah, 'rgba(168,85,247,0.5)', 'VAH', 3);
      line(session.val, 'rgba(168,85,247,0.5)', 'VAL', 3);
      line(session.vwap, 'rgba(96,165,250,0.7)', 'VWAP', 3);
    }
    const marks = (data.signals || []).filter((s) => s.time).map((s) => ({
      time: snapT(s.time - 900), position: s.side === 'SELL' ? 'aboveBar' : 'belowBar', shape: s.side === 'SELL' ? 'arrowDown' : 'arrowUp',
      color: s.valid ? (s.side === 'SELL' ? RED : GREEN) : '#64748b', text: `${s.grade}${s.valid ? '' : ' (skip)'}`,
    }));
    if (showFlow) {
      const have = new Set(times);
      const STRONG = new Set(['absorb_bull', 'absorb_bear', 'div_bull', 'div_bear']);
      (flow?.bars || []).filter((b) => b.flags?.some((f) => STRONG.has(f)) && have.has(b.time)).forEach((b) => {
        const bull = b.flags.filter((f) => STRONG.has(f) && flowIsBull(f));
        const bear = b.flags.filter((f) => STRONG.has(f) && !flowIsBull(f));
        if (bear.length) marks.push({ time: b.time, position: 'aboveBar', shape: 'circle', color: 'rgba(239,68,68,0.85)', text: bear.map(flowMarkText).join(' ') });
        if (bull.length) marks.push({ time: b.time, position: 'belowBar', shape: 'circle', color: 'rgba(34,197,94,0.85)', text: bull.map(flowMarkText).join(' ') });
      });
    }
    // structure labels (SMC ZONES: BOS / CHoCH on the 1H, the setups), from the server as ready-made marks
    (data.marks || []).filter((m) => m.time >= times[0]).forEach((m) => marks.push({ ...m, time: snapT(m.time) }));
    marks.sort((a, b) => a.time - b.time);
    markersRef.current?.setMarkers(marks);
  }, [data, showRejected, levels, drafts, flow, showFlow, session]);

  // draw mode: pointer events on an overlay, converted with the chart's own scales
  const pos = (e) => { const r = e.currentTarget.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; };
  const finish = () => {
    const d = drag;
    setDrag(null);
    if (!d || Math.abs(d.y1 - d.y0) < 4) return;
    const series = seriesRef.current;
    const ts = chartRef.current?.timeScale();
    const pa = series?.coordinateToPrice(d.y0);
    const pb = series?.coordinateToPrice(d.y1);
    if (pa == null || pb == null) return;
    const bars = data?.bars || [];
    const t = ts?.coordinateToTime(Math.min(d.x0, d.x1));
    onDrawn?.({ top: Math.max(pa, pb), bottom: Math.min(pa, pb), start_time: typeof t === 'number' ? t : (bars.length ? bars[0].time : null),
                last: lastBar.current ? lastBar.current.close : bars.length ? bars[bars.length - 1].close : null });
  };
  return (
    <div style={{ position: 'relative' }}>
      <div ref={el} style={{ width: '100%', cursor: onPick ? 'crosshair' : 'default' }} />
      {!atLatest && !drawMode && (
        <button className="btn btn-sm btn-secondary" style={{ position: 'absolute', right: 70, bottom: 36, zIndex: 4, opacity: 0.9 }}
                onClick={() => chartRef.current?.timeScale().scrollToPosition(0, false)} title="Back to the latest candle">Latest ⇥</button>
      )}
      {drawMode && (
        <div style={{ position: 'absolute', inset: 0, cursor: 'crosshair', zIndex: 5, touchAction: 'none' }}
             onPointerDown={(e) => { const p = pos(e); e.currentTarget.setPointerCapture(e.pointerId); setDrag({ x0: p.x, y0: p.y, x1: p.x, y1: p.y }); }}
             onPointerMove={(e) => { if (drag) { const p = pos(e); setDrag({ ...drag, x1: p.x, y1: p.y }); } }}
             onPointerUp={finish}>
          {drag && (
            <div style={{ position: 'absolute', left: Math.min(drag.x0, drag.x1), top: Math.min(drag.y0, drag.y1), width: Math.abs(drag.x1 - drag.x0) || 2,
                          height: Math.abs(drag.y1 - drag.y0), border: `1px dashed ${AMBER}`, background: 'rgba(245,158,11,0.15)' }} />
          )}
          <div style={{ position: 'absolute', top: 8, left: 8, background: 'rgba(15,23,42,0.85)', color: AMBER, padding: '4px 8px', borderRadius: 6, fontSize: 12, fontWeight: 700 }}>
            Drag a box over the zone · Esc or “Draw zone” again to stop</div>
        </div>
      )}
    </div>
  );
}
