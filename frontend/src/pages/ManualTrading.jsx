/**
 * Manual Trading — trade a strategy by hand with the platform doing the arithmetic.
 *
 * Pick a strategy (WICKWALL v2 is the first), and its entry confirmations stand in bold at the top. The chart shows the
 * zones the algorithm mapped (red = sell zones, green = buy zones) and yours (blue). Every zone can be accepted,
 * rejected, moved or resized, and discussed with Claude. The order panel takes only the direction and the lots: the
 * stop comes from the rejection and the targets from the zone map, both of which you can override. Positions can be
 * closed whole or in part and their SL/TP moved from here. The journal records every gold / US Tech trade on the
 * account — including the ones opened by hand in MT5 — with a rule check at entry and exit, and asks why you exited
 * when you closed by hand.
 */
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query';
import { createChart, CandlestickSeries, createSeriesMarkers } from 'lightweight-charts';
import {
  Crosshair, ShieldCheck, Layers, BookOpen, Zap, Sunrise, MessageSquare, Check, X, Pencil, Trash2, Plus, Send,
  Loader2, ChevronDown, ChevronUp, Bell, BellOff, RefreshCw, Square, Copy, Activity, Search,
} from 'lucide-react';
import { wickwall } from '../services/api';
import { qk, confirmOnLive } from '../services/servers';
import { RectanglePrimitive } from '../components/CustomChartPrimitives';
import OrderFlowPanel from '../components/manual/OrderFlowPanel';
import { flowIsBull, flowMarkText } from '../components/manual/flowMarks';

const muted = { color: 'var(--text-secondary, #8b949e)' };
const input = { width: 'auto', padding: '6px 8px', background: 'var(--bg-tertiary)', border: '1px solid var(--border)', borderRadius: 6, color: 'var(--text-primary)', fontSize: 13 };
const GREEN = '#22c55e';
const RED = '#ef4444';
const BLUE = '#3b82f6';
const AMBER = '#f59e0b';
const fmt = (v, d = 2) => (v == null || Number.isNaN(+v) ? '—' : (+v).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d }));
const money = (v) => (v == null ? '—' : `${v < 0 ? '−' : ''}$${Math.abs(v).toFixed(2)}`);
const when = (iso) => (iso ? new Date(iso).toLocaleString('en-GB', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—');
const errText = (e) => e?.response?.data?.detail || e?.message || 'failed';
const dp = (sym, price) => {
  if (sym === 'XAUUSD') return 2;
  if (sym === 'US Tech 100') return 1;
  const p = Math.abs(+price || 0);
  return p >= 1000 ? 2 : p >= 50 ? 3 : p >= 5 ? 4 : 5;
};
const QUICK = [{ symbol: 'XAUUSD', label: 'Gold' }, { symbol: 'US Tech 100', label: 'US Tech 100' }, { symbol: 'USDX', label: 'USDX' }];
const FIRST_COUNT = { M5: 2000, M15: 2000, H1: 1500, H4: 800, D1: 400 };

async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch {
    window.prompt('Copy this and paste it to Claude:', text);
    return false;
  }
}

function zoneForClaude({ symbol, tf, z, source, price, digits, flow }) {
  const st = flow?.state;
  const at = flow?.zone;
  return [
    `Check this zone with me (AlgoEdge Manual Trading).`,
    `Market: ${symbol}, ${tf} chart, price now ${fmt(price, digits)}.`,
    `Zone: ${z.side} ${fmt(z.bottom, digits)}–${fmt(z.top, digits)} (${source}).`,
    z.note ? `My reasons: ${z.note}` : null,
    st ? `Order flow now: ${st.label} (buyers ${st.buy_pct != null ? Math.round(st.buy_pct * 100) : '?'}% of the last ${st.bars} bars).` : null,
    at ? `At the nearest zone: ${at.verdict}${at.for?.length ? ` — ${at.for.map((f) => f.text).join(', ')}` : ''}.` : null,
    `Is it a valid zone under my rules (any zone price retested and rejected), what would confirm it, and what would break it?`,
  ].filter(Boolean).join('\n');
}

// ── Market picker ────────────────────────────────────────────────────────
function SymbolPicker({ symbol, onChange }) {
  const [q, setQ] = useState('');
  const { data: list = [] } = useQuery({ queryKey: qk('ww-symbols', q), queryFn: () => wickwall.symbols(q).then((r) => r.data), staleTime: 600000 });
  const go = (v) => { const x = (v || '').trim(); if (x) { onChange(x); setQ(''); } };
  return (
    <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
      {QUICK.map((i) => (
        <button key={i.symbol} className={`btn btn-sm ${symbol === i.symbol ? 'btn-primary' : 'btn-secondary'}`} onClick={() => go(i.symbol)}>{i.label}</button>
      ))}
      <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
        <Search size={13} style={muted} />
        <input list="ww-symbol-list" value={q} placeholder={QUICK.some((x) => x.symbol === symbol) ? 'other market…' : symbol}
               onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') go(q); }}
               onBlur={() => { if (list.some((x) => x.symbol === q)) go(q); }} style={{ ...input, width: 150 }} />
        <datalist id="ww-symbol-list">{list.map((x) => <option key={x.symbol} value={x.symbol}>{x.label}{x.flow ? ' · order flow' : ''}</option>)}</datalist>
      </div>
    </div>
  );
}

function Card({ title, icon: Icon, right, children, style }) {
  return (
    <div className="card" style={{ marginBottom: 16, ...style }}>
      {(title || right) && (
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, marginBottom: 10, flexWrap: 'wrap' }}>
          <h3 className="card-title" style={{ margin: 0, display: 'flex', alignItems: 'center', gap: 8 }}>{Icon && <Icon size={16} />}{title}</h3>
          {right}
        </div>
      )}
      {children}
    </div>
  );
}

function Check1({ c }) {
  const color = c.ok === true ? GREEN : c.ok === false ? RED : '#94a3b8';
  return (
    <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start', fontSize: 13, padding: '3px 0' }}>
      <span style={{ color, fontWeight: 700, width: 14 }}>{c.ok === true ? '✓' : c.ok === false ? '✗' : '·'}</span>
      <span><b>{c.rule}</b> <span style={muted}>— {c.detail}</span></span>
    </div>
  );
}

// ── Bold confirmations ───────────────────────────────────────────────────
function Confirmations({ strategy, symbol }) {
  const [open, setOpen] = useState(true);
  if (!strategy) return null;
  const inst = strategy.instruments.find((i) => i.symbol === symbol);
  return (
    <div className="card" style={{ marginBottom: 16, borderLeft: `4px solid ${AMBER}` }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <h3 className="card-title" style={{ margin: 0, display: 'flex', gap: 8, alignItems: 'center' }}>
          <ShieldCheck size={18} color={AMBER} /> {strategy.name}: entry confirmations
        </h3>
        <button className="btn btn-sm btn-secondary" onClick={() => setOpen(!open)}>{open ? <ChevronUp size={14} /> : <ChevronDown size={14} />}</button>
      </div>
      {open && (
        <>
          <ol style={{ margin: '10px 0 6px 18px', padding: 0 }}>
            {strategy.confirmations.map((c, i) => (
              <li key={i} style={{ fontWeight: 700, fontSize: 15, lineHeight: 1.55, margin: '2px 0' }}>{c}</li>
            ))}
          </ol>
          {inst && (
            <div style={{ display: 'flex', gap: 18, flexWrap: 'wrap', marginTop: 8, fontSize: 13.5 }}>
              <div><span style={muted}>{inst.label} rules: </span><b>{inst.rules.join('  ·  ')}</b></div>
              <div style={muted}>Tested Dec 2025 – Dec 2026: {inst.tested.trades} trades, {Math.round(inst.tested.win * 100)}% won,
                {' '}+{inst.tested.avg_r}R avg, PF {inst.tested.pf}, max DD {inst.tested.max_dd_r}R</div>
            </div>
          )}
          {strategy.plan_differences?.length > 0 && (
            <div style={{ marginTop: 10, fontSize: 13 }}>
              <span style={{ color: AMBER, fontWeight: 700 }}>Where this differs from your plan</span>
              <ul style={{ margin: '4px 0 0 18px', padding: 0 }}>
                {strategy.plan_differences.map((d, i) => <li key={i} style={{ lineHeight: 1.5 }}>{d}</li>)}
              </ul>
            </div>
          )}
        </>
      )}
    </div>
  );
}

// ── Chart ────────────────────────────────────────────────────────────────
// Candles with the zone map. Draw mode: drag a box on the chart and it becomes a draft zone (save it in Zones).
// Scrolling to the left edge asks the page for older bars (up to about a year of M15).
function ZoneChart({ data, digits, showRejected, onPick, levels, drawMode, onDrawn, drafts, flow, showFlow, session, onChartReady, onNearLeftEdge, viewKey }) {
  const el = useRef(null);
  const chartRef = useRef(null);
  const seriesRef = useRef(null);
  const markersRef = useRef(null);
  const decor = useRef({ prims: [], lines: [] });
  const pickRef = useRef(onPick);
  const edgeRef = useRef(onNearLeftEdge);
  const shownKey = useRef(null);
  const [drag, setDrag] = useState(null);
  useEffect(() => { pickRef.current = onPick; }, [onPick]);
  useEffect(() => { edgeRef.current = onNearLeftEdge; }, [onNearLeftEdge]);

  useEffect(() => {
    const chart = createChart(el.current, {
      height: 520,
      layout: { background: { color: 'transparent' }, textColor: '#9aa4b2', fontSize: 11, attributionLogo: false },
      grid: { vertLines: { color: 'rgba(148,163,184,0.07)' }, horzLines: { color: 'rgba(148,163,184,0.07)' } },
      rightPriceScale: { borderColor: 'rgba(148,163,184,0.2)' },
      timeScale: { borderColor: 'rgba(148,163,184,0.2)', timeVisible: true, secondsVisible: false },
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
    chart.timeScale().subscribeVisibleLogicalRangeChange((r) => { if (r && r.from < 25) edgeRef.current?.(); });
    const ro = new ResizeObserver(() => el.current && chart.applyOptions({ width: el.current.clientWidth }));
    ro.observe(el.current);
    onChartReady?.(chart);
    return () => { ro.disconnect(); onChartReady?.(null); chart.remove(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    seriesRef.current?.applyOptions({ priceFormat: { type: 'price', precision: digits, minMove: 1 / 10 ** digits } });
  }, [digits]);

  useEffect(() => {
    const series = seriesRef.current;
    const chart = chartRef.current;
    if (!series || !data) return;
    for (const p of decor.current.prims) { try { series.detachPrimitive(p); } catch { /* gone */ } }
    for (const l of decor.current.lines) { try { series.removePriceLine(l); } catch { /* gone */ } }
    decor.current = { prims: [], lines: [] };
    const bars = data.bars || [];
    // keep the view where the trader left it when bars are added (refresh, older history); reset on a new market
    const keep = shownKey.current === viewKey ? chart.timeScale().getVisibleRange() : null;
    series.setData(bars);
    if (keep) { try { chart.timeScale().setVisibleRange(keep); } catch { /* outside the data */ } }
    shownKey.current = viewKey;
    if (!bars.length) return;
    const times = bars.map((b) => b.time);
    const snapT = (t) => { const i = times.findIndex((x) => x >= t); return i < 0 ? times[times.length - 1] : times[i]; };
    const box = (z, fill, border, label) => {
      const p = new RectanglePrimitive({ time: snapT(Math.max(z.born || times[0], times[0])), price: z.top }, { time: null, price: z.bottom }, fill,
        { borderColor: border, label, labelColor: border });
      series.attachPrimitive(p);
      decor.current.prims.push(p);
    };
    // Draw the 5 nearest zones above and below price (all of them are in the Zones table); a chart with every
    // zone of a busy month on it hides the ones that matter today.
    const last = bars[bars.length - 1].close;
    const live = (data.zones || []).filter((z) => showRejected || z.review !== 'rejected');
    const above = live.filter((z) => z.bottom > last).sort((a, b) => a.bottom - b.bottom).slice(0, 5);
    const below = live.filter((z) => z.top < last).sort((a, b) => b.top - a.top).slice(0, 5);
    const inside = live.filter((z) => z.bottom <= last && z.top >= last);
    [...inside, ...above, ...below].forEach((z) => {
      if (z.review === 'edited') return;                         // your corrected copy is drawn instead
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
    (data.positions || []).forEach((p) => {
      line(p.entry, '#e2e8f0', `${p.side} ${p.lots}`, 2);
      if (p.sl) line(p.sl, RED, 'SL');
      if (p.tp) line(p.tp, GREEN, 'TP');
    });
    if (levels?.ok) {
      line(levels.sl, 'rgba(239,68,68,0.7)', 'plan SL', 1);
      line(levels.tp1, 'rgba(245,158,11,0.8)', 'plan TP1', 1);
      line(levels.tp2, 'rgba(34,197,94,0.7)', 'plan TP2', 1);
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
      // only the rarer, stronger signs on the candles (absorption, divergence); fades and large-trader turns are
      // common enough to bury the chart, so they stay in the order-flow panel
      const STRONG = new Set(['absorb_bull', 'absorb_bear', 'div_bull', 'div_bear']);
      (flow?.bars || []).filter((b) => b.flags?.some((f) => STRONG.has(f)) && have.has(b.time)).forEach((b) => {
        const bull = b.flags.filter((f) => STRONG.has(f) && flowIsBull(f));
        const bear = b.flags.filter((f) => STRONG.has(f) && !flowIsBull(f));
        if (bear.length) marks.push({ time: b.time, position: 'aboveBar', shape: 'circle', color: 'rgba(239,68,68,0.85)', text: bear.map(flowMarkText).join(' ') });
        if (bull.length) marks.push({ time: b.time, position: 'belowBar', shape: 'circle', color: 'rgba(34,197,94,0.85)', text: bull.map(flowMarkText).join(' ') });
      });
    }
    marks.sort((a, b) => a.time - b.time);
    markersRef.current?.setMarkers(marks);
  }, [data, showRejected, levels, drafts, flow, showFlow, session, viewKey]);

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
                last: bars.length ? bars[bars.length - 1].close : null });
  };
  return (
    <div style={{ position: 'relative' }}>
      <div ref={el} style={{ width: '100%', cursor: onPick ? 'crosshair' : 'default' }} />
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

// ── Order panel ──────────────────────────────────────────────────────────
function OrderPanel({ symbol, onLevels, onDone }) {
  const [side, setSide] = useState('BUY');
  const [lots, setLots] = useState(0.01);
  const [sl, setSl] = useState('');
  const [tp, setTp] = useState('');
  const [lv, setLv] = useState(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState(null);

  useEffect(() => {
    let live = true;
    const go = () => wickwall.preview({ symbol, side, sl: sl === '' ? null : +sl, lots: +lots || null })
      .then(({ data }) => { if (live) { setLv(data); onLevels(data); } })
      .catch((e) => live && setLv({ ok: false, error: errText(e) }));
    go();
    const id = setInterval(go, 10000);
    return () => { live = false; clearInterval(id); };
    // onLevels is a setter from the parent; re-running on it would loop
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [symbol, side, sl, lots]);

  const place = async () => {
    if (!lv?.ok) return;
    const target = tp === '' ? lv.tp2 : +tp;
    const sp = lv.split || { tp1_lots: lots, runner_lots: lots };
    if (!confirmOnLive(`Place 2 ${side} trades on ${symbol} at market, SL ${fmt(lv.sl, dp(symbol))}: ${sp.tp1_lots} lots to TP1 ${fmt(lv.tp1, dp(symbol))} and ${sp.runner_lots} lots to ${fmt(target, dp(symbol))}`)) return;
    setBusy(true); setMsg(null);
    try {
      const { data } = await wickwall.order({ symbol, side, lots: +lots, sl: sl === '' ? null : +sl, tp: tp === '' ? null : +tp });
      const bad = (data.checks || []).filter((c) => c.ok === false).map((c) => c.rule);
      const warn = (data.warnings || []).length ? ` Note: ${data.warnings.join('; ')}.` : '';
      setMsg({ ok: true, text: `Placed #${(data.tickets || []).filter(Boolean).join(' and #')}. ${bad.length ? `Rules missed: ${bad.join(', ')}.` : 'All checked rules met.'}${warn}` });
      onDone();
    } catch (e) { setMsg({ ok: false, text: errText(e) }); }
    setBusy(false);
  };

  const d = dp(symbol);
  return (
    <Card title="Order" icon={Crosshair}>
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8, marginBottom: 10 }}>
        {['BUY', 'SELL'].map((s) => (
          <button key={s} className="btn" onClick={() => setSide(s)}
                  style={{ background: side === s ? (s === 'BUY' ? GREEN : RED) : 'var(--bg-tertiary)', color: side === s ? '#fff' : 'var(--text-primary)', fontWeight: 700 }}>{s}</button>
        ))}
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
        <label style={{ fontSize: 12 }}><span style={muted}>Lots (yours)</span>
          <input type="number" step="0.01" min="0" value={lots} onChange={(e) => setLots(e.target.value)} style={{ ...input, width: '100%' }} /></label>
        <label style={{ fontSize: 12 }}><span style={muted}>Stop loss (blank = from the rejection)</span>
          <input type="number" step="any" value={sl} placeholder={lv?.ok ? fmt(lv.sl, d) : ''} onChange={(e) => setSl(e.target.value)} style={{ ...input, width: '100%' }} /></label>
        <label style={{ fontSize: 12, gridColumn: 'span 2' }}><span style={muted}>Take profit (blank = next zone)</span>
          <input type="number" step="any" value={tp} placeholder={lv?.ok ? fmt(lv.tp2, d) : ''} onChange={(e) => setTp(e.target.value)} style={{ ...input, width: '100%' }} /></label>
      </div>
      {lv && !lv.ok && <p style={{ color: RED, fontSize: 13 }}>{lv.error}</p>}
      {lv?.ok && (
        <div style={{ marginTop: 12, fontSize: 13.5, lineHeight: 1.7 }}>
          <div style={{ display: 'grid', gridTemplateColumns: 'auto 1fr', columnGap: 12 }}>
            <span style={muted}>Entry {lv.live_price ? '(live)' : '(last close)'}</span><b>{fmt(lv.entry, d)}</b>
            <span style={muted}>Stop loss</span><b style={{ color: RED }}>{fmt(lv.sl, d)} <span style={muted}>({fmt(lv.risk_price, d)} · {fmt(lv.risk_price / lv.atr15, 2)} ATR)</span></b>
            <span style={muted}>Trades</span><b>{lv.split ? `${lv.split.tp1_lots} to TP1 + ${lv.split.runner_lots} runner` : '—'}</b>
            <span style={muted}>TP1 · first trade closes, runner to BE</span><b style={{ color: AMBER }}>{fmt(lv.tp1, d)}</b>
            <span style={muted}>TP2 · runner, next zone</span><b style={{ color: GREEN }}>{fmt(tp === '' ? lv.tp2 : +tp, d)} <span style={muted}>({lv.tp2_r}R)</span></b>
            <span style={muted}>Risk</span><b>{lv.risk_money != null ? money(lv.risk_money) : lv.risk_money_per_lot != null ? `${money(lv.risk_money_per_lot)} per lot` : '—'}</b>
            <span style={muted}>Zone</span><span>{lv.zone ? `${lv.zone.method_label} ${fmt(lv.zone.bottom, d)}–${fmt(lv.zone.top, d)}` : <span style={{ color: AMBER }}>not at a {side} zone</span>}</span>
          </div>
          {[...(lv.notes || []), ...(lv.split?.note ? [lv.split.note] : [])].map((n, i) => <div key={i} style={{ color: AMBER, fontSize: 12.5 }}>• {n}</div>)}
        </div>
      )}
      <button className="btn btn-primary" style={{ width: '100%', marginTop: 12, fontWeight: 700 }} disabled={busy || !lv?.ok || !(+lots > 0)} onClick={place}>
        {busy ? <Loader2 className="spin" size={14} /> : `${side} ${lv?.split?.total ?? lots} ${symbol} (2 trades)`}
      </button>
      {msg && <p style={{ fontSize: 13, color: msg.ok ? GREEN : RED, marginTop: 8 }}>{msg.text}</p>}
    </Card>
  );
}

// ── Positions ────────────────────────────────────────────────────────────
function Positions({ rows, onDone }) {
  const [edit, setEdit] = useState({});
  const act = async (fn, label) => {
    if (!confirmOnLive(label)) return;
    try { await fn(); onDone(); } catch (e) { alert(errText(e)); }
  };
  if (!rows?.length) return <p style={muted}>No open gold or US Tech positions.</p>;
  return (
    <div style={{ overflow: 'auto' }}>
      <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
        <thead><tr style={muted}>{['Ticket', 'Symbol', 'Side', 'Lots', 'Entry', 'Price', 'SL', 'TP', 'P/L', 'From', 'Grade', ''].map((h) => <th key={h} style={{ textAlign: 'left', padding: 6 }}>{h}</th>)}</tr></thead>
        <tbody>
          {rows.map((p) => {
            const e = edit[p.ticket] || {};
            const d = dp(p.symbol);
            return (
              <tr key={p.ticket} style={{ borderTop: '1px solid var(--border)' }}>
                <td style={{ padding: 6 }}>{p.ticket}</td><td>{p.symbol}</td>
                <td style={{ color: p.side === 'BUY' ? GREEN : RED, fontWeight: 700 }}>{p.side}</td><td>{p.lots}</td>
                <td>{fmt(p.entry, d)}</td><td>{fmt(p.price, d)}</td>
                <td><input style={{ ...input, width: 90 }} placeholder={fmt(p.sl, d)} value={e.sl ?? ''} onChange={(ev) => setEdit({ ...edit, [p.ticket]: { ...e, sl: ev.target.value } })} /></td>
                <td><input style={{ ...input, width: 90 }} placeholder={fmt(p.tp, d)} value={e.tp ?? ''} onChange={(ev) => setEdit({ ...edit, [p.ticket]: { ...e, tp: ev.target.value } })} /></td>
                <td style={{ color: p.profit >= 0 ? GREEN : RED, fontWeight: 600 }}>{money(p.profit)}</td>
                <td>{p.source === 'platform' ? 'page' : p.magic === 0 ? 'MT5 (hand)' : `bot ${p.magic}`}</td>
                <td>{p.journal?.grade || '—'}{p.journal?.leg === 'tp1' ? ' · TP1 trade' : p.journal?.leg === 'runner' ? ' · runner' : ''}{p.journal?.tp1_done ? ' · BE ✓' : ''}</td>
                <td style={{ whiteSpace: 'nowrap', display: 'flex', gap: 4, padding: 4 }}>
                  <button className="btn btn-sm btn-secondary" disabled={!e.sl && !e.tp}
                          onClick={() => act(() => wickwall.modify({ ticket: p.ticket, sl: e.sl ? +e.sl : null, tp: e.tp ? +e.tp : null }), `Move SL/TP on #${p.ticket}`)}>Set</button>
                  <button className="btn btn-sm btn-secondary" onClick={() => act(() => wickwall.modify({ ticket: p.ticket, sl: p.entry }), `Stop to breakeven on #${p.ticket}`)}>BE</button>
                  <button className="btn btn-sm btn-secondary" onClick={() => act(() => wickwall.close({ ticket: p.ticket, fraction: 0.5 }), `Close half of #${p.ticket}`)}>½</button>
                  <button className="btn btn-sm" style={{ background: RED, color: '#fff' }} onClick={() => act(() => wickwall.close({ ticket: p.ticket }), `Close #${p.ticket}`)}>Close</button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

// ── Zone discussion ──────────────────────────────────────────────────────
function Thread({ symbol, zone, onClose, digits }) {
  const qc = useQueryClient();
  const key = zone.key;
  const { data: msgs = [] } = useQuery({ queryKey: qk('ww-thread', key), queryFn: () => wickwall.thread(key).then((r) => r.data) });
  const { data: checks } = useQuery({ queryKey: qk('ww-check', symbol, zone.top, zone.bottom),
    queryFn: () => wickwall.checkZone(symbol, zone.top, zone.bottom, zone.side).then((r) => r.data.checks) });
  const [text, setText] = useState('');
  const [ask, setAsk] = useState(true);
  const [busy, setBusy] = useState(false);
  const send = async () => {
    if (!text.trim()) return;
    setBusy(true);
    try {
      await wickwall.comment({ key, symbol, body: text, ask_claude: ask, zone: { side: zone.side, top: zone.top, bottom: zone.bottom, method_label: zone.method_label || 'your zone', note: zone.note } });
      setText('');
      qc.invalidateQueries({ queryKey: qk('ww-thread', key) });
    } catch (e) { alert(errText(e)); }
    setBusy(false);
  };
  const d = digits;
  return (
    <Card title={`Discuss: ${zone.side} ${fmt(zone.bottom, d)}–${fmt(zone.top, d)}`} icon={MessageSquare}
          right={<button className="btn btn-sm btn-secondary" onClick={onClose}><X size={14} /></button>} style={{ borderLeft: `3px solid ${BLUE}` }}>
      {checks && <div style={{ marginBottom: 10 }}>{checks.map((c, i) => <Check1 key={i} c={c} />)}</div>}
      <div style={{ maxHeight: 320, overflow: 'auto', display: 'flex', flexDirection: 'column', gap: 8, marginBottom: 10 }}>
        {msgs.length === 0 && <p style={muted}>No notes yet. Ask about this zone: is it valid, what would confirm it, what could break it.</p>}
        {msgs.map((m) => (
          <div key={m.id} style={{ alignSelf: m.author === 'trader' ? 'flex-end' : 'flex-start', maxWidth: '85%', background: m.author === 'trader' ? 'rgba(59,130,246,0.15)' : 'var(--bg-tertiary)', padding: '8px 10px', borderRadius: 8, fontSize: 13.5, whiteSpace: 'pre-wrap' }}>
            <div style={{ ...muted, fontSize: 11, marginBottom: 2 }}>{m.author === 'trader' ? 'You' : 'Claude'} · {when(m.time)}</div>{m.body}
          </div>
        ))}
      </div>
      <div style={{ display: 'flex', gap: 8 }}>
        <textarea value={text} onChange={(e) => setText(e.target.value)} rows={2} placeholder="Your note or question about this zone"
                  style={{ ...input, flex: 1, resize: 'vertical' }} />
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          <button className="btn btn-primary btn-sm" disabled={busy || !text.trim()} onClick={send}>{busy ? <Loader2 size={14} className="spin" /> : <Send size={14} />}</button>
          <span style={{ fontSize: 11, ...muted, display: 'flex', gap: 4, alignItems: 'center', whiteSpace: 'nowrap' }}><input type="checkbox" style={{ width: 'auto' }} checked={ask} onChange={(e) => setAsk(e.target.checked)} />ask Claude</span>
        </div>
      </div>
    </Card>
  );
}

// ── Zones tab ────────────────────────────────────────────────────────────
function Zones({ symbol, tf, digits, data, flow, showRejected, setShowRejected, draft, setDraft, drafts, setDrafts, onDone, discuss, setDiscuss }) {
  const [edit, setEdit] = useState(null);       // { key, top, bottom, side, auto_id?, id? }
  const [copied, setCopied] = useState(null);
  const d = digits;
  const bars = data?.bars || [];
  const price = bars.length ? bars[bars.length - 1].close : null;
  const copyZone = async (z, source) => {
    await copyText(zoneForClaude({ symbol, tf, z, source, price, digits: d, flow }));
    setCopied(z.key || `${z.bottom}-${z.top}`);
    setTimeout(() => setCopied(null), 2500);
  };
  const copyAll = async () => {
    const mineAll = (data?.my_zones || []).filter((z) => z.status === 'active');
    const lines = mineAll.map((z) => `- ${z.side} ${fmt(z.bottom, d)}–${fmt(z.top, d)}${z.auto_id ? ' (algorithm zone I accepted/corrected)' : ' (mine)'}${z.note ? `: ${z.note}` : ''}`);
    await copyText([`My zones on ${symbol} (${tf}), price now ${fmt(price, d)}. Check them against my rules and today's news:`, ...lines,
      flow?.state ? `Order flow now: ${flow.state.label}.` : null].filter(Boolean).join('\n'));
    setCopied('all');
    setTimeout(() => setCopied(null), 2500);
  };
  const saveDraft = (z, i) => run(async () => {
    await wickwall.addZone({ symbol, side: z.side, top: +(+z.top).toFixed(d), bottom: +(+z.bottom).toFixed(d), valid_days: 10, note: z.note || null,
                             start_time: z.start_time, timeframe: tf });
    setDrafts((ds) => ds.filter((_, j) => j !== i));
  });
  const CopyBtn = ({ z, source }) => (
    <button className="btn btn-sm btn-secondary" title="Copy for Claude (paste it in your Claude chat)" onClick={() => copyZone(z, source)}>
      {copied === (z.key || `${z.bottom}-${z.top}`) ? <Check size={13} /> : <Copy size={13} />}</button>
  );
  const run = async (fn) => { try { await fn(); onDone(); } catch (e) { alert(errText(e)); } };
  const saveEdit = () => run(async () => {
    if (edit.id) await wickwall.editZone(edit.id, { top: +edit.top, bottom: +edit.bottom, side: edit.side, note: edit.note });
    else await wickwall.addZone({ symbol, side: edit.side, top: +edit.top, bottom: +edit.bottom, auto_id: edit.auto_id, note: edit.note, valid_days: 10, timeframe: tf });
    setEdit(null);
  });
  const addMine = () => run(async () => {
    await wickwall.addZone({ symbol, side: draft.side, top: Math.max(+draft.a, +draft.b), bottom: Math.min(+draft.a, +draft.b), valid_days: +draft.days || 10, note: draft.note || null });
    setDraft({ side: 'BOTH', a: '', b: '', days: 10, note: '', picking: false });
  });
  const auto = (data?.zones || []).filter((z) => showRejected || z.review !== 'rejected');
  const mine = (data?.my_zones || []).filter((z) => z.status === 'active' && !z.auto_id);
  const Row = ({ z, children, color }) => (
    <tr style={{ borderTop: '1px solid var(--border)' }}>
      <td style={{ padding: 6, color, fontWeight: 700 }}>{z.side}</td>
      <td>{fmt(z.bottom, d)} – {fmt(z.top, d)}</td>
      {children}
    </tr>
  );
  return (
    <>
      <Card title="Mark your own zone" icon={Plus}
            right={<span style={{ ...muted, fontSize: 12 }}>Fastest: press <b>Draw zone</b> above the chart and drag a box over the zone. Or type the prices, or “Pick on chart”.</span>}>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'flex-end' }}>
          <select value={draft.side} onChange={(e) => setDraft({ ...draft, side: e.target.value })} style={{ ...input, width: 130 }}>
            <option value="BOTH">Both ways</option><option value="SELL">Sell zone</option><option value="BUY">Buy zone</option>
          </select>
          <input style={{ ...input, width: 110 }} placeholder="price A" value={draft.a} onChange={(e) => setDraft({ ...draft, a: e.target.value })} />
          <input style={{ ...input, width: 110 }} placeholder="price B" value={draft.b} onChange={(e) => setDraft({ ...draft, b: e.target.value })} />
          <input style={{ ...input, width: 70 }} title="days valid" value={draft.days} onChange={(e) => setDraft({ ...draft, days: e.target.value })} />
          <input style={{ ...input, flex: 1, minWidth: 160 }} placeholder="why this zone (optional)" value={draft.note} onChange={(e) => setDraft({ ...draft, note: e.target.value })} />
          <button className={`btn btn-sm ${draft.picking ? 'btn-primary' : 'btn-secondary'}`} onClick={() => setDraft({ ...draft, picking: !draft.picking, a: draft.picking ? draft.a : '', b: draft.picking ? draft.b : '' })}>
            {draft.picking ? 'Picking…' : 'Pick on chart'}</button>
          <button className="btn btn-sm btn-primary" disabled={!draft.a || !draft.b} onClick={addMine}>Add zone</button>
        </div>
      </Card>
      {!!drafts.length && (
        <Card title="Drawn zones: save or discard" icon={Square} style={{ borderLeft: `3px solid ${AMBER}` }}>
          {drafts.map((z, i) => (
            <div key={i} style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', padding: '4px 0', borderTop: i ? '1px solid var(--border)' : 'none' }}>
              <select value={z.side} onChange={(e) => setDrafts((ds) => ds.map((x, j) => (j === i ? { ...x, side: e.target.value } : x)))} style={{ ...input, width: 110 }}>
                <option value="SELL">Sell zone</option><option value="BUY">Buy zone</option><option value="BOTH">Both ways</option>
              </select>
              <input style={{ ...input, width: 100 }} value={z.bottom} onChange={(e) => setDrafts((ds) => ds.map((x, j) => (j === i ? { ...x, bottom: e.target.value } : x)))} />
              <span style={muted}>–</span>
              <input style={{ ...input, width: 100 }} value={z.top} onChange={(e) => setDrafts((ds) => ds.map((x, j) => (j === i ? { ...x, top: e.target.value } : x)))} />
              <input style={{ ...input, flex: 1, minWidth: 180 }} placeholder="why this zone (e.g. news rejected here 10th, OB on the 5th)" value={z.note || ''}
                     onChange={(e) => setDrafts((ds) => ds.map((x, j) => (j === i ? { ...x, note: e.target.value } : x)))} />
              <button className="btn btn-sm btn-primary" onClick={() => saveDraft(z, i)}><Check size={13} /> Save</button>
              <button className="btn btn-sm btn-secondary" onClick={() => setDrafts((ds) => ds.filter((_, j) => j !== i))}><X size={13} /></button>
            </div>
          ))}
        </Card>
      )}
      {discuss && <Thread symbol={symbol} zone={discuss} onClose={() => setDiscuss(null)} digits={d} />}
      <Card title="Zones" icon={Layers} right={<span style={{ fontSize: 12, ...muted, display: 'flex', gap: 10, alignItems: 'center' }}>
        <button className="btn btn-sm btn-secondary" onClick={copyAll} title="Copy all your zones to paste in your Claude chat">{copied === 'all' ? <Check size={13} /> : <Copy size={13} />} Copy my zones for Claude</button>
        <input type="checkbox" style={{ width: 'auto' }} checked={showRejected} onChange={(e) => setShowRejected(e.target.checked)} /> show rejected zones</span>}>
        <p style={{ ...muted, fontSize: 12, margin: '0 0 8px' }}>To discuss a zone in your Claude chat: press <Copy size={11} /> and paste it there, or just tell Claude “check my zones on {symbol}”: it reads them from here.
          {data && !data.wickwall && <> · <b style={{ color: AMBER }}>WICKWALL is not tested on {symbol}</b>: the algorithm's zones here ({(data.zone_methods || []).join(', ')}) are a starting map only.</>}</p>
        {edit && (
          <div style={{ display: 'flex', gap: 8, marginBottom: 10, alignItems: 'center', flexWrap: 'wrap', background: 'var(--bg-tertiary)', padding: 8, borderRadius: 8 }}>
            <b>Correct zone:</b>
            <select value={edit.side} onChange={(e) => setEdit({ ...edit, side: e.target.value })} style={{ ...input, width: 90 }}><option>BUY</option><option>SELL</option><option>BOTH</option></select>
            <input style={{ ...input, width: 110 }} value={edit.bottom} onChange={(e) => setEdit({ ...edit, bottom: e.target.value })} />
            <input style={{ ...input, width: 110 }} value={edit.top} onChange={(e) => setEdit({ ...edit, top: e.target.value })} />
            <input style={{ ...input, flex: 1 }} placeholder="note" value={edit.note || ''} onChange={(e) => setEdit({ ...edit, note: e.target.value })} />
            <button className="btn btn-sm btn-primary" onClick={saveEdit}>Save</button>
            <button className="btn btn-sm btn-secondary" onClick={() => setEdit(null)}>Cancel</button>
          </div>
        )}
        <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
          <thead><tr style={muted}>{['Side', 'Range', 'Source', 'Your review', ''].map((h) => <th key={h} style={{ textAlign: 'left', padding: 6 }}>{h}</th>)}</tr></thead>
          <tbody>
            {mine.map((z) => (
              <Row key={z.key} z={z} color={BLUE}>
                <td>your zone{z.note ? ` · ${z.note}` : ''}</td><td>—</td>
                <td style={{ display: 'flex', gap: 4, padding: 4 }}>
                  <CopyBtn z={z} source="my zone" />
                  <button className="btn btn-sm btn-secondary" title="Discuss" onClick={() => setDiscuss({ ...z, key: z.key })}><MessageSquare size={13} /></button>
                  <button className="btn btn-sm btn-secondary" title="Edit" onClick={() => setEdit({ id: z.id, side: z.side, top: z.top, bottom: z.bottom, note: z.note })}><Pencil size={13} /></button>
                  <button className="btn btn-sm btn-secondary" title="Delete" onClick={() => run(() => wickwall.deleteZone(z.id))}><Trash2 size={13} /></button>
                </td>
              </Row>
            ))}
            {auto.map((z) => (
              <Row key={z.key} z={z} color={z.side === 'SELL' ? RED : GREEN}>
                <td>{z.method_label}{z.flipped ? ' (flipped)' : ''}</td>
                <td style={{ color: z.review === 'rejected' ? RED : z.review ? BLUE : undefined }}>{z.review || 'not reviewed'}</td>
                <td style={{ display: 'flex', gap: 4, padding: 4 }}>
                  <CopyBtn z={z} source={`algorithm: ${z.method_label}`} />
                  <button className="btn btn-sm btn-secondary" title="Discuss" onClick={() => setDiscuss(z)}><MessageSquare size={13} /></button>
                  <button className="btn btn-sm btn-secondary" title="Accept" onClick={() => run(() => wickwall.reviewZone({ symbol, auto_id: z.auto_id, action: 'accept', layers: data?.layers?.join(',') }))}><Check size={13} /></button>
                  <button className="btn btn-sm btn-secondary" title="Reject" onClick={() => run(() => wickwall.reviewZone({ symbol, auto_id: z.auto_id, action: 'reject', layers: data?.layers?.join(',') }))}><X size={13} /></button>
                  <button className="btn btn-sm btn-secondary" title="Correct (move / resize)" onClick={() => setEdit({ auto_id: z.auto_id, side: z.side, top: z.top.toFixed(d), bottom: z.bottom.toFixed(d) })}><Pencil size={13} /></button>
                  {z.review && <button className="btn btn-sm btn-secondary" title="Undo review" onClick={() => run(() => wickwall.reviewZone({ symbol, auto_id: z.auto_id, action: 'reset' }))}>↺</button>}
                </td>
              </Row>
            ))}
          </tbody>
        </table>
      </Card>
    </>
  );
}

// ── Signals, journal, brief ──────────────────────────────────────────────
function Signals({ symbol }) {
  const { data = [] } = useQuery({ queryKey: qk('ww-signals', symbol), queryFn: () => wickwall.signals(symbol, 30).then((r) => r.data), refetchInterval: 30000 });
  if (!data.length) return <p style={muted}>No setups yet. The engine checks every minute and alerts on Telegram.</p>;
  const d = dp(symbol);
  return data.map((s) => (
    <div key={s.id} style={{ borderTop: '1px solid var(--border)', padding: '8px 0', fontSize: 13.5 }}>
      <b style={{ color: s.side === 'SELL' ? RED : GREEN }}>{s.grade} {s.side}</b> at {fmt(s.entry, d)} · {when(new Date(s.time * 1000).toISOString())}
      {' '}· <span style={muted}>{s.zone?.method_label} {fmt(s.zone?.bottom, d)}–{fmt(s.zone?.top, d)}</span>
      <div style={muted}>{(s.confirmations || []).join(', ')}</div>
      <div>SL {fmt(s.sl, d)} · TP1 {fmt(s.tp1, d)} · TP2 {fmt(s.tp2, d)} ({s.tp2_r}R)
        {!s.valid && <span style={{ color: AMBER }}> · skip: {(s.skip_reasons || []).join(', ')}</span>}</div>
    </div>
  ));
}

function Journal({ symbol }) {
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: qk('ww-journal', symbol), queryFn: () => wickwall.journal(symbol).then((r) => r.data), refetchInterval: 60000 });
  const [open, setOpen] = useState(null);
  const [reason, setReason] = useState({});
  if (!data) return <Loader2 className="spin" size={18} />;
  const s = data.summary;
  const save = async (t) => {
    await wickwall.editJournal(t.id, { exit_reason: reason[t.id] ?? t.exit_reason ?? '', notes: t.notes });
    qc.invalidateQueries({ queryKey: qk('ww-journal', symbol) });
  };
  return (
    <>
      <div className="metrics-grid" style={{ marginBottom: 12 }}>
        {[['Closed trades', s.closed], ['Win rate', s.win_rate == null ? '—' : `${Math.round(s.win_rate * 100)}%`], ['Total', `${s.total_r >= 0 ? '+' : ''}${s.total_r}R`],
          ['Rules followed', s.rules_followed_pct == null ? '—' : `${Math.round(s.rules_followed_pct * 100)}%`],
          ['Avg R when followed', s.avg_r_followed ?? '—'], ['Avg R when broken', s.avg_r_broken ?? '—'], ['Need your exit reason', s.needs_reason]]
          .map(([l, v]) => <div key={l} className="metric-card"><div className="metric-label">{l}</div><div className="metric-value" style={{ fontSize: 20, color: l.startsWith('Need') && v ? AMBER : undefined }}>{v}</div></div>)}
      </div>
      <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
        <thead><tr style={muted}>{['Opened', 'Symbol', 'Side', 'From', 'Grade', 'Rules', 'Outcome', 'R', 'P/L', ''].map((h) => <th key={h} style={{ textAlign: 'left', padding: 6 }}>{h}</th>)}</tr></thead>
        <tbody>
          {data.trades.map((t) => (
            <Fragment key={t.id}>
              <tr style={{ borderTop: '1px solid var(--border)', background: t.needs_reason ? 'rgba(245,158,11,0.08)' : undefined, cursor: 'pointer' }} onClick={() => setOpen(open === t.id ? null : t.id)}>
                <td style={{ padding: 6 }}>{when(t.open_time)}</td><td>{t.symbol}</td>
                <td style={{ color: t.side === 'BUY' ? GREEN : RED, fontWeight: 700 }}>{t.side}</td>
                <td>{t.source === 'platform' ? 'page' : 'MT5 (hand)'}</td><td>{t.grade || '—'}</td>
                <td style={{ color: t.rules_followed ? GREEN : t.rules_followed === false ? RED : undefined }}>{t.rules_followed == null ? '—' : t.rules_followed ? 'followed' : 'broken'}</td>
                <td>{t.status === 'OPEN' ? 'open' : t.outcome}</td>
                <td style={{ color: (t.r ?? 0) >= 0 ? GREEN : RED }}>{t.r == null ? '—' : `${t.r > 0 ? '+' : ''}${t.r}`}</td>
                <td>{money(t.pnl)}</td>
                <td>{t.needs_reason ? <b style={{ color: AMBER }}>why did you exit?</b> : open === t.id ? <ChevronUp size={14} /> : <ChevronDown size={14} />}</td>
              </tr>
              {open === t.id && (
                <tr><td colSpan={10} style={{ padding: '6px 10px 14px', background: 'var(--bg-tertiary)' }}>
                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
                    <div><b>Entry check</b> <span style={muted}>{(t.confirmations || []).join(', ')}</span>{(t.checks || []).map((c, i) => <Check1 key={i} c={c} />)}</div>
                    <div><b>Exit check</b>{(t.exit_review || []).map((c, i) => <Check1 key={i} c={c} />)}
                      <div style={{ marginTop: 8 }}><span style={muted}>Why did you exit?</span>
                        <div style={{ display: 'flex', gap: 6, marginTop: 4 }}>
                          <input style={{ ...input, flex: 1 }} value={reason[t.id] ?? t.exit_reason ?? ''} onChange={(e) => setReason({ ...reason, [t.id]: e.target.value })} placeholder="e.g. news in 5 minutes, momentum died at the zone" />
                          <button className="btn btn-sm btn-primary" onClick={() => save(t)}>Save</button>
                        </div></div>
                    </div>
                  </div>
                </td></tr>
              )}
            </Fragment>
          ))}
        </tbody>
      </table>
      {!data.trades.length && <p style={muted}>No trades yet. Every gold / US Tech trade on this account lands here, including ones you open in MT5.</p>}
    </>
  );
}

function Brief() {
  const [fresh, setFresh] = useState(false);
  const { data, isFetching, refetch } = useQuery({ queryKey: qk('ww-brief', fresh), queryFn: () => wickwall.brief(fresh).then((r) => r.data) });
  if (!data) return <Loader2 className="spin" size={18} />;
  return (
    <>
      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 8 }}>
        <span style={muted}>Built {when(data.time)}. Sent on Telegram on weekdays at the time set above.</span>
        <button className="btn btn-sm btn-secondary" onClick={() => { setFresh(true); refetch(); }}>{isFetching ? <Loader2 size={13} className="spin" /> : <RefreshCw size={13} />} Rebuild now</button>
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: 12 }}>
        {(data.symbols || []).map((s) => (
          <div key={s.symbol} className="card" style={{ margin: 0 }}>
            <h4 style={{ margin: '0 0 6px' }}>{s.label} <span style={{ color: s.trend === 'up' ? GREEN : RED, fontSize: 13 }}>{fmt(s.price, dp(s.symbol))} · daily trend {s.trend}</span></h4>
            {s.error ? <p style={{ color: RED }}>{s.error}</p> : (
              <div style={{ fontSize: 13.5, lineHeight: 1.6 }}>
                <div><b style={{ color: RED }}>Sell zones above:</b> {s.above.map((z) => `${fmt(z.bottom, dp(s.symbol))}–${fmt(z.top, dp(s.symbol))}`).join(', ') || 'none near'}</div>
                <div><b style={{ color: GREEN }}>Buy zones below:</b> {s.below.map((z) => `${fmt(z.bottom, dp(s.symbol))}–${fmt(z.top, dp(s.symbol))}`).join(', ') || 'none near'}</div>
                {!!s.inside.length && <div><b style={{ color: AMBER }}>Price is inside:</b> {s.inside.map((z) => `${z.side} ${fmt(z.bottom, dp(s.symbol))}–${fmt(z.top, dp(s.symbol))}`).join(', ')}</div>}
                <div style={muted}>Your zones: {s.your_zones} · rejected/corrected: {s.rejected}</div>
              </div>
            )}
          </div>
        ))}
      </div>
      <h4 style={{ margin: '14px 0 6px' }}>High-impact news today (UTC)</h4>
      {(data.news || []).length ? data.news.map((n, i) => <div key={i} style={{ fontSize: 13.5 }}><b>{n.time?.slice(11, 16)}</b> {n.title}</div>) : <p style={muted}>None.</p>}
    </>
  );
}

// ── Page ─────────────────────────────────────────────────────────────────
const TABS = [
  { id: 'zones', label: 'Zones', icon: Layers }, { id: 'positions', label: 'Positions', icon: Crosshair },
  { id: 'signals', label: 'Signals', icon: Zap }, { id: 'journal', label: 'Journal', icon: BookOpen },
  { id: 'brief', label: 'Morning brief', icon: Sunrise },
];

export default function ManualTrading() {
  const qc = useQueryClient();
  const [strategyId, setStrategyId] = useState('wickwall');
  const [symbol, setSymbol] = useState('XAUUSD');
  const [tf, setTf] = useState('M15');
  const [tab, setTab] = useState('zones');
  const [levels, setLevels] = useState(null);
  const [showRejected, setShowRejected] = useState(false);
  const [discuss, setDiscuss] = useState(null);
  const [draft, setDraft] = useState({ side: 'BOTH', a: '', b: '', days: 10, note: '', picking: false });
  const [drawMode, setDrawMode] = useState(false);
  const [drafts, setDrafts] = useState([]);
  const [showFlow, setShowFlow] = useState(true);
  const [mainChart, setMainChart] = useState(null);
  const [counts, setCounts] = useState({});
  const [layer15, setLayer15] = useState(false);
  const layers = layer15 ? 'clu15' : '';
  const viewKey = `${symbol}|${tf}`;
  const count = counts[viewKey] || FIRST_COUNT[tf] || 2000;

  const { data: strategies } = useQuery({ queryKey: qk('ww-strategies'), queryFn: () => wickwall.strategies().then((r) => r.data), staleTime: 3600000 });
  const { data: status } = useQuery({ queryKey: qk('ww-status'), queryFn: () => wickwall.status().then((r) => r.data), refetchInterval: 60000 });
  // history (big, fetched once per depth) + the live tail (small, every 15 s): one merged chart
  const { data: hist, isFetching: histBusy } = useQuery({ queryKey: qk('ww-chart-hist', symbol, tf, count, layers), queryFn: () => wickwall.chart(symbol, tf, count, layers).then((r) => r.data),
    staleTime: 300000, placeholderData: (prev) => (prev && prev.symbol && prev.tf === tf ? prev : undefined) });
  const { data: tail, isFetching } = useQuery({ queryKey: qk('ww-chart', symbol, tf, layers), queryFn: () => wickwall.chart(symbol, tf, 300, layers).then((r) => r.data), refetchInterval: 15000,
    placeholderData: keepPreviousData });
  const { data: flow } = useQuery({ queryKey: qk('ww-flow', symbol, tf), queryFn: () => wickwall.orderflow(symbol, tf, 300).then((r) => r.data), refetchInterval: 10000 });
  const { data: positions } = useQuery({ queryKey: qk('ww-positions'), queryFn: () => wickwall.positions().then((r) => r.data), refetchInterval: 5000 });
  const strategy = useMemo(() => (strategies || []).find((s) => s.id === strategyId), [strategies, strategyId]);
  const chart = useMemo(() => {
    const live = tail && tail.symbol && (tail.symbol === hist?.symbol || !hist) && tail.tf === tf ? tail : null;
    if (!live) return hist && hist.tf === tf ? hist : null;
    const lb = live.bars || [];
    if (!hist || hist.symbol !== live.symbol || hist.tf !== tf || !lb.length) return live;
    const first = lb[0].time;
    return { ...live, bars: [...(hist.bars || []).filter((b) => b.time < first), ...lb], count: hist.count, cap: hist.cap };
  }, [hist, tail, tf]);
  const lastPrice = chart?.bars?.length ? chart.bars[chart.bars.length - 1].close : null;
  const digits = dp(chart?.symbol || symbol, lastPrice);
  const tradable = chart ? chart.wickwall : ['XAUUSD', 'US Tech 100'].includes(symbol);

  const loadOlder = useCallback(() => {
    if (histBusy || !hist?.cap) return;
    if ((hist.bars || []).length < count - 5) return;          // the broker has no older bars than this
    if (count >= hist.cap) return;
    setCounts((c) => ({ ...c, [viewKey]: Math.min(count * 2, hist.cap) }));
  }, [histBusy, hist, count, viewKey]);

  useEffect(() => {
    if (!drawMode) return undefined;
    const k = (e) => { if (e.key === 'Escape') setDrawMode(false); };
    window.addEventListener('keydown', k);
    return () => window.removeEventListener('keydown', k);
  }, [drawMode]);

  const changeSymbol = (x) => { setSymbol(x); setDiscuss(null); setDrafts([]); setLevels(null); setDrawMode(false); };
  const refresh = () => ['ww-chart', 'ww-chart-hist', 'ww-positions', 'ww-journal', 'ww-signals', 'ww-flow'].forEach((k) => qc.invalidateQueries({ queryKey: qk(k) }));
  const pick = draft.picking ? (price) => setDraft((d) => (d.a === '' ? { ...d, a: price.toFixed(digits) } : { ...d, b: price.toFixed(digits), picking: false })) : null;
  const onDrawn = ({ top, bottom, start_time, last }) => {
    const side = last == null ? 'BOTH' : bottom > last ? 'SELL' : top < last ? 'BUY' : 'BOTH';
    setDrafts((ds) => [...ds, { side, top: (+top).toFixed(digits), bottom: (+bottom).toFixed(digits), start_time, note: '' }]);
    setTab('zones');
  };
  const alertsOn = status?.settings?.alerts;

  return (
    <div className="page">
      <div className="page-header" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
        <h1 className="page-title" style={{ display: 'flex', gap: 10, alignItems: 'center' }}><Crosshair size={22} /> Manual Trading</h1>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', justifyContent: 'flex-end', maxWidth: 1000 }}>
          <span style={{ ...muted, fontSize: 12 }}>Strategy</span>
          <select value={strategyId} onChange={(e) => setStrategyId(e.target.value)} style={{ ...input, width: 150, fontWeight: 700 }}>
            {(strategies || [{ id: 'wickwall', name: 'WICKWALL v2' }]).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </select>
          <SymbolPicker symbol={symbol} onChange={changeSymbol} />
          <select value={tf} onChange={(e) => setTf(e.target.value)} style={{ ...input, width: 80 }}>{['M5', 'M15', 'H1', 'H4', 'D1'].map((t) => <option key={t}>{t}</option>)}</select>
          <button className="btn btn-sm btn-secondary" title="Telegram alerts" onClick={() => wickwall.saveSettings({ alerts: !alertsOn }).then(() => qc.invalidateQueries({ queryKey: qk('ww-status') }))}>
            {alertsOn ? <Bell size={14} /> : <BellOff size={14} />} {alertsOn ? 'Alerts on' : 'Alerts off'}</button>
          <input style={{ ...input, width: 70 }} title="Morning brief time (UTC)" defaultValue={status?.settings?.brief_utc || '06:30'} key={status?.settings?.brief_utc}
                 onBlur={(e) => wickwall.saveSettings({ brief_utc: e.target.value })
                   .then(() => qc.invalidateQueries({ queryKey: qk('ww-status') }))
                   .catch((er) => window.alert(errText(er)))} />
          <span style={{ fontSize: 12, color: status?.engine?.running ? GREEN : RED }}>● engine {status?.engine?.running ? 'running' : 'stopped'}</span>
          {status && status.market_alerts_here === false && (
            <span style={{ ...muted, fontSize: 12 }} title="Setups, zone alerts and the morning brief come from one server only">market alerts come from the other server</span>)}
        </div>
      </div>

      <Confirmations strategy={strategy} symbol={symbol} />

      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 2.2fr) minmax(300px, 1fr)', gap: 16, alignItems: 'start' }}>
        <div>
          <Card title={`${chart?.symbol || symbol} · ${tf}`} icon={Layers} right={<span style={{ ...muted, fontSize: 12, display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            {(isFetching || histBusy) && <Loader2 size={12} className="spin" />}
            <button className={`btn btn-sm ${drawMode ? 'btn-primary' : 'btn-secondary'}`} onClick={() => setDrawMode(!drawMode)} title="Drag a box on the chart to mark a zone">
              <Square size={13} /> {drawMode ? 'Drawing…' : 'Draw zone'}</button>
            <label style={{ display: 'flex', gap: 4, alignItems: 'center' }}><input type="checkbox" style={{ width: 'auto' }} checked={showFlow} onChange={(e) => setShowFlow(e.target.checked)} /> order-flow marks</label>
            <label style={{ display: 'flex', gap: 4, alignItems: 'center' }} title="15m zones price came back to and was rejected from at least twice. Tested: adds profit on US Tech 100 (lower win rate), not on gold.">
              <input type="checkbox" style={{ width: 'auto' }} checked={layer15} onChange={(e) => setLayer15(e.target.checked)} /> 15m retest zones</label>
            <span><span style={{ color: RED }}>■</span> sell <span style={{ color: GREEN }}>■</span> buy <span style={{ color: BLUE }}>■</span> yours <span style={{ color: AMBER }}>■</span> draft</span>
            {chart?.bars?.length ? <span title="Scroll left for older bars">{chart.bars.length.toLocaleString()} bars{chart.count >= chart.cap ? ' (max)' : ''}</span> : null}
            {draft.picking && <b style={{ color: AMBER }}> · click the chart: {draft.a === '' ? 'first edge' : 'second edge'}</b>}</span>}>
            <ZoneChart data={chart} digits={digits} showRejected={showRejected} onPick={pick} levels={levels} drawMode={drawMode} onDrawn={onDrawn}
                       drafts={drafts} flow={flow} showFlow={showFlow} session={flow?.session} onChartReady={setMainChart} onNearLeftEdge={loadOlder} viewKey={viewKey} />
          </Card>
          <Card title="Order flow: who is pushing price" icon={Activity}>
            <OrderFlowPanel data={flow} mainChart={mainChart} digits={digits} />
          </Card>
        </div>
        {tradable ? <OrderPanel symbol={symbol} onLevels={setLevels} onDone={refresh} /> : (
          <Card title="Orders" icon={Crosshair}>
            <p style={{ fontSize: 13.5 }}>WICKWALL trades <b>Gold</b> and <b>US Tech 100</b>. {chart?.symbol || symbol} is here to map zones and read order flow
              {chart?.symbol === 'USDX' ? ': the dollar index, built from CME FX futures with the DXY weights. A falling dollar usually lifts gold.' : '.'}</p>
          </Card>
        )}
      </div>

      <div style={{ display: 'flex', gap: 6, marginBottom: 12, flexWrap: 'wrap' }}>
        {TABS.map(({ id, label, icon: Icon }) => (
          <button key={id} className={`btn btn-sm ${tab === id ? 'btn-primary' : 'btn-secondary'}`} onClick={() => setTab(id)}><Icon size={14} /> {label}
            {id === 'positions' && positions?.length ? ` (${positions.length})` : ''}{id === 'zones' && drafts.length ? ` (${drafts.length} to save)` : ''}</button>
        ))}
      </div>
      {tab === 'zones' && <Zones symbol={chart?.symbol || symbol} tf={tf} digits={digits} data={chart} flow={flow} showRejected={showRejected} setShowRejected={setShowRejected}
                                 draft={draft} setDraft={setDraft} drafts={drafts} setDrafts={setDrafts} onDone={refresh} discuss={discuss} setDiscuss={setDiscuss} />}
      {tab === 'positions' && <Card title="Open positions" icon={Crosshair}><Positions rows={positions} onDone={refresh} /></Card>}
      {tab === 'signals' && <Card title={`Setups on ${symbol}`} icon={Zap}><Signals symbol={symbol} /></Card>}
      {tab === 'journal' && <Card title="Journal" icon={BookOpen}><Journal symbol={tradable ? symbol : undefined} /></Card>}
      {tab === 'brief' && <Card title="Morning brief" icon={Sunrise}><Brief /></Card>}
    </div>
  );
}
