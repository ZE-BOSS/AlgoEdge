// SMC ZONES on one volatility index (backend/wickwall/smc.py): the 1H trend from structure, the fresh 1H zones nearest
// price, the zone being watched after a tap, the 5m setup (limit / SL / TP) once the 5m confirms, how these setups
// went on the last month, and whether this index alerts you. Entries are yours: nothing is placed from here.
import { Bell, BellOff, Crosshair, Loader2 } from 'lucide-react';
import { AMBER, GREEN, RED, dp, fmt, muted } from './common';
import { Card } from './ui';
import useSmcAlerts from './useSmcAlerts';

const day = (ts) => (ts ? new Date(ts * 1000).toLocaleString('en-GB', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', timeZone: 'UTC' }) + ' UTC' : '—');
const STATUS = { pending: 'limit waiting', open: 'filled, running', won: 'won (1R)', lost: 'stopped', missed: 'TP printed before the fill', expired: 'limit expired' };

export default function SmcPanel({ symbol, data, strategy }) {
  const v = data?.smc;
  const [alertsOn, toggle] = useSmcAlerts(strategy);
  const last = data?.bars?.length ? data.bars[data.bars.length - 1].close : null;
  const d = dp(symbol, last);
  if (!v) return <Card title="SMC ZONES" icon={Crosshair}><p style={muted}><Loader2 size={13} className="spin" /> Loading…</p></Card>;
  if (v.error) return <Card title="SMC ZONES" icon={Crosshair}><p style={{ color: AMBER, fontSize: 13 }}>Could not run it on {symbol}: {v.error}</p></Card>;
  const on = alertsOn.includes(symbol);
  const trendCol = v.trend === 'UP' ? GREEN : v.trend === 'DOWN' ? RED : AMBER;
  const px = last ?? v.last;
  const above = (v.zones || []).filter((z) => z.bottom > px).sort((a, b) => a.bottom - b.bottom).slice(0, 3);
  const below = (v.zones || []).filter((z) => z.top < px).sort((a, b) => b.top - a.top).slice(0, 3);
  const s = v.live_setup;
  const st = v.stats || {};
  const zl = (z) => `${fmt(z.bottom, d)}–${fmt(z.top, d)}`;

  return (
    <Card title={`SMC ZONES · ${v.label}`} icon={Crosshair}
          right={<button className="btn btn-sm btn-secondary" onClick={() => toggle(symbol)} title="Telegram and site alerts: price at a 1H zone, and the 5m confirmation">
            {on ? <Bell size={13} /> : <BellOff size={13} />} {on ? 'Alerts on' : 'Alerts off'}</button>}>
      <div style={{ fontSize: 13.5, lineHeight: 1.6 }}>
        <div>1H structure: <b style={{ color: trendCol }}>{v.trend}</b> <span style={muted}>· the last BOS / CHoCH levels are the dashed lines</span></div>
        <div><b style={{ color: RED }}>Supply above:</b> {above.map((z) => `${zl(z)} (${z.method_label.replace('1H supply ', '')})`).join(', ') || 'none fresh'}</div>
        <div><b style={{ color: GREEN }}>Demand below:</b> {below.map((z) => `${zl(z)} (${z.method_label.replace('1H demand ', '')})`).join(', ') || 'none fresh'}</div>
      </div>

      <div style={{ marginTop: 10, padding: 10, borderRadius: 8, background: 'var(--bg-tertiary)', fontSize: 13 }}>
        {s ? (
          <>
            <div style={{ fontWeight: 700, color: s.side === 'BUY' ? GREEN : RED }}>{s.side} setup: 5m CHoCH at the 1H zone ({day(s.t)})</div>
            <div>Limit {fmt(s.entry, d)} · SL {fmt(s.sl, d)} · TP {fmt(s.tp, d)} (1R) · runner {fmt(s.tp2, d)}</div>
            <div style={muted}>{STATUS[s.status] || s.status}. The limit is good for 24 h or until price reaches the TP first.</div>
          </>
        ) : v.watching ? (
          <>
            <div style={{ fontWeight: 700, color: v.watching.side === 'BUY' ? GREEN : RED }}>Price tapped {v.watching.method_label} {zl(v.watching)} ({day(v.watching.tap_t)})</div>
            <div style={muted}>Watch the 5m for a CHoCH ({v.watching.side === 'BUY' ? 'a close above the last lower high' : 'a close below the last higher low'}); you get an alert with the limit, SL and TP when it prints.</div>
          </>
        ) : <div style={muted}>No zone in play: waiting for price to tap a fresh 1H zone in the trend's direction.</div>}
      </div>

      <div style={{ marginTop: 10, fontSize: 12.5 }}>
        <div style={muted}>These rules on the last month of 5m bars (1R target, after the spread):</div>
        {st.trades ? (
          <div><b>{st.trades}</b> filled · <b>{st.win_rate}%</b> won · <b style={{ color: st.total_r >= 0 ? GREEN : RED }}>{st.total_r >= 0 ? '+' : ''}{st.total_r}R</b> · max drawdown {st.max_dd_r}R · worst run {st.losing_streak} losses</div>
        ) : <div style={muted}>No filled setups on the bars loaded.</div>}
        {(v.recent || []).length > 0 && (
          <div style={{ overflowX: 'auto', marginTop: 6 }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
              <thead><tr style={muted}>{['Setup', 'Side', 'Limit', 'SL', 'Result'].map((h) => <th key={h} style={{ textAlign: 'left', padding: 3 }}>{h}</th>)}</tr></thead>
              <tbody>
                {v.recent.map((x, i) => (
                  <tr key={i} style={{ borderTop: '1px solid var(--border)' }}>
                    <td style={{ padding: 3 }}>{day(x.t).replace(' UTC', '')}</td>
                    <td style={{ color: x.side === 'BUY' ? GREEN : RED }}>{x.side}</td>
                    <td>{fmt(x.entry, d)}</td><td>{fmt(x.sl, d)}</td>
                    <td style={{ color: x.r == null ? undefined : x.r >= 0 ? GREEN : RED }}>{x.r == null ? (STATUS[x.status] || x.status) : `${x.r >= 0 ? '+' : ''}${x.r.toFixed(2)}R`}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
      <div style={{ ...muted, fontSize: 11.5, marginTop: 8 }}>
        Areas to watch for your own confirmation, not trades to take blindly. As a fixed rule set this method did not hold an edge in the 2026 test
        (Jan–Sep slightly positive, Oct–Dec negative), so read the 5m reaction yourself before you enter.
      </div>
    </Card>
  );
}

export function SmcAlertsList({ strategy }) {
  const [on, toggle] = useSmcAlerts(strategy);
  return (
    <div style={{ display: 'grid', gap: 2 }}>
      {(strategy?.instruments || []).map((i) => (
        <label key={i.symbol} style={{ display: 'flex', gap: 6, alignItems: 'center', fontSize: 12.5 }}>
          <input type="checkbox" style={{ width: 'auto' }} checked={on.includes(i.symbol)} onChange={() => toggle(i.symbol)} />
          <span>{i.label}</span>
        </label>
      ))}
    </div>
  );
}
