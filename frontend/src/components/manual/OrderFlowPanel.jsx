/**
 * Order flow under the Manual Trading chart: who is pushing price, and when they are running out.
 *
 * From the CME futures behind the market (Databento trades, aggressor side): a buyers-vs-sellers gauge over the last
 * bars, the state (in control / fading / absorbing), what the flow says at the zone price is in, a delta histogram with
 * the cumulative delta (time-synced to the price chart), the bars that flagged absorption, exhaustion or large traders,
 * and the session's large prints. Read-only: it never trades.
 */
import { useEffect, useRef } from 'react';
import { createChart, HistogramSeries, LineSeries } from 'lightweight-charts';
import { Activity } from 'lucide-react';
import { flowIsBull } from './flowMarks';

const GREEN = '#22c55e';
const RED = '#ef4444';
const AMBER = '#f59e0b';
const muted = { color: 'var(--text-secondary, #8b949e)' };

const num = (v, d = 0) => (v == null ? '—' : (+v).toLocaleString('en-US', { maximumFractionDigits: d, minimumFractionDigits: d }));
const ago = (s) => (s == null ? 'no stream' : s < 120 ? 'live' : s < 3600 ? `${Math.round(s / 60)} min behind` : `${Math.round(s / 3600)} h behind (market closed?)`);
const biasColor = (b) => (b === 'bull' ? GREEN : b === 'bear' ? RED : '#94a3b8');

function DeltaChart({ bars, mainChart, units }) {
  const el = useRef(null);
  const ref = useRef(null);
  useEffect(() => {
    const chart = createChart(el.current, {
      height: 150,
      layout: { background: { color: 'transparent' }, textColor: '#9aa4b2', fontSize: 10, attributionLogo: false },
      grid: { vertLines: { visible: false }, horzLines: { color: 'rgba(148,163,184,0.07)' } },
      rightPriceScale: { borderColor: 'rgba(148,163,184,0.2)' },
      leftPriceScale: { visible: true, borderColor: 'rgba(148,163,184,0.2)' },
      timeScale: { borderColor: 'rgba(148,163,184,0.2)', timeVisible: true, secondsVisible: false },
      crosshair: { mode: 0 },
    });
    const hist = chart.addSeries(HistogramSeries, { priceScaleId: 'right', priceFormat: { type: 'volume' } });
    const cvd = chart.addSeries(LineSeries, { priceScaleId: 'left', color: '#60a5fa', lineWidth: 2, priceFormat: { type: 'volume' } });
    ref.current = { chart, hist, cvd };
    const ro = new ResizeObserver(() => el.current && chart.applyOptions({ width: el.current.clientWidth }));
    ro.observe(el.current);
    return () => { ro.disconnect(); chart.remove(); ref.current = null; };
  }, []);

  useEffect(() => {
    if (!ref.current) return;
    const rows = (bars || []).filter((b) => b.delta != null);
    ref.current.hist.setData(rows.map((b) => ({ time: b.time, value: b.delta, color: b.delta >= 0 ? 'rgba(34,197,94,0.7)' : 'rgba(239,68,68,0.7)' })));
    ref.current.cvd.setData(rows.map((b) => ({ time: b.time, value: b.cvd })));
  }, [bars]);

  useEffect(() => {
    if (!mainChart || !ref.current) return undefined;
    const sync = (r) => { if (r && ref.current) { try { ref.current.chart.timeScale().setVisibleRange(r); } catch { /* range outside the flow bars */ } } };
    mainChart.timeScale().subscribeVisibleTimeRangeChange(sync);
    sync(mainChart.timeScale().getVisibleRange());
    return () => { try { mainChart.timeScale().unsubscribeVisibleTimeRangeChange(sync); } catch { /* chart gone */ } };
  }, [mainChart, bars]);

  return (
    <div>
      <div style={{ ...muted, fontSize: 11, display: 'flex', gap: 14 }}>
        <span><span style={{ color: GREEN }}>■</span>/<span style={{ color: RED }}>■</span> delta per bar ({units}: bought at the ask minus sold at the bid)</span>
        <span><span style={{ color: '#60a5fa' }}>━</span> cumulative delta (left scale)</span>
      </div>
      <div ref={el} style={{ width: '100%' }} />
    </div>
  );
}

export default function OrderFlowPanel({ data, mainChart, digits = 2 }) {
  if (!data) return <div style={{ ...muted, fontSize: 13 }}>Loading order flow…</div>;
  if (!data.available) return <div style={{ ...muted, fontSize: 13 }}>{data.reason}</div>;
  const st = data.state;
  const units = data.source?.units === '$M' ? '$ million' : 'contracts';
  const buyPct = st?.buy_pct != null ? Math.round(st.buy_pct * 100) : null;
  const flagged = (data.bars || []).filter((b) => b.flags?.length).slice(-8).reverse();
  const z = data.zone;
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, alignItems: 'baseline' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <Activity size={16} color={biasColor(st?.bias)} />
          <b style={{ fontSize: 16, color: biasColor(st?.bias) }}>{st?.label || 'Not enough bars yet'}</b>
        </div>
        <span style={{ ...muted, fontSize: 12 }}>{data.source?.name} · {ago(data.live_lag_s)}</span>
      </div>

      {buyPct != null && (
        <div>
          <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12, marginBottom: 3 }}>
            <span style={{ color: GREEN, fontWeight: 700 }}>Buyers {buyPct}% · {num(st.buy)}</span>
            <span style={muted}>last {st.bars} bars · cumulative delta {st.delta_z > 0 ? '+' : ''}{st.delta_z}σ · price {st.price_move_atr > 0 ? '+' : ''}{st.price_move_atr} ATR</span>
            <span style={{ color: RED, fontWeight: 700 }}>{num(st.sell)} · {100 - buyPct}% Sellers</span>
          </div>
          <div style={{ display: 'flex', height: 10, borderRadius: 5, overflow: 'hidden', background: 'var(--bg-tertiary)' }}>
            <div style={{ width: `${buyPct}%`, background: GREEN }} /><div style={{ flex: 1, background: RED }} />
          </div>
        </div>
      )}

      {z && (
        <div style={{ borderLeft: `3px solid ${z.for.length && !z.against.length ? (z.direction === 'down' ? RED : GREEN) : AMBER}`, padding: '6px 10px', background: 'var(--bg-tertiary)', borderRadius: 6, fontSize: 13.5 }}>
          <b>At {z.side} zone {num(z.bottom, digits)}–{num(z.top, digits)}</b> <span style={muted}>({z.label})</span>: <b>{z.verdict}</b>
          {!!z.for.length && <div style={{ color: z.direction === 'down' ? RED : GREEN }}>For a move {z.direction}: {z.for.map((f) => f.text).join(' · ')}</div>}
          {!!z.against.length && <div style={{ color: AMBER }}>Against: {z.against.map((f) => f.text).join(' · ')}</div>}
          {z.candle && <div style={{ color: z.candle.with ? (z.direction === 'down' ? RED : GREEN) : AMBER }}>{z.candle.text}
            <span style={muted}> · on US Tech, rejection candles with flow this way did 3× better in testing (45 trades)</span></div>}
        </div>
      )}

      <DeltaChart bars={data.bars} mainChart={mainChart} units={units} />

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: 12, fontSize: 12.5 }}>
        <div>
          <b>Recent flow signals</b>
          {!flagged.length && <div style={muted}>None in the bars shown.</div>}
          {flagged.map((b) => (
            <div key={b.time} style={{ display: 'flex', gap: 8, padding: '2px 0' }}>
              <span style={{ ...muted, width: 92 }}>{new Date(b.time * 1000).toLocaleString('en-GB', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' })}</span>
              <span>{b.flags.map((f) => <span key={f} style={{ color: flowIsBull(f) ? GREEN : RED, marginRight: 8 }}>{data.legend?.[f] || f}</span>)}</span>
            </div>
          ))}
        </div>
        {data.session && (
          <div>
            <b>Today's futures session</b> <span style={muted}>(in this chart's prices)</span>
            <div>POC <b>{num(data.session.poc, digits)}</b> · value area {num(data.session.val, digits)}–{num(data.session.vah, digits)} · VWAP {num(data.session.vwap, digits)}</div>
            <div style={muted}>Session delta {num(data.session.session_delta)} · last 30 min {num(data.session.delta_30m)}</div>
            {!!data.session.big_prints?.length && (
              <div style={{ marginTop: 4 }}>Large trades:{' '}
                {data.session.big_prints.slice(-6).reverse().map((p, i) => (
                  <span key={i} style={{ color: p.side === 'buy' ? GREEN : RED, marginRight: 8 }}>{p.side} {num(p.size)} @ {num(p.price, digits)}</span>
                ))}
              </div>
            )}
          </div>
        )}
        <div style={muted}>
          <b style={{ color: 'var(--text-primary)' }}>Reading it</b>
          <div><b>Absorb</b>: heavy volume, the aggressive side got nowhere — passive orders soaked it up.</div>
          <div><b>Div</b>: a new high (low) made with less buying (selling) than the last one.</div>
          <div><b>Fade</b>: price still going, but each bar's push is smaller.</div>
          <div><b>Big</b>: large single trades turned to the other side.</div>
        </div>
      </div>
    </div>
  );
}
