// VOL PLAYBOOK v2 on one volatility index (backend/wickwall/playbook.py): the index's tested setup, the direction,
// the setup on the 4H candle that just closed (take it from here), the script's own open trade, its recent trades
// and how they went, and whether this index alerts you.
import { useEffect, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Bell, BellOff, Gauge, Loader2 } from 'lucide-react';
import { wickwall } from '../../services/api';
import { qk, confirmOnLive } from '../../services/servers';
import { AMBER, GREEN, RED, dp, errText, fmt, input, muted } from './common';
import { Card } from './ui';
import { usePref } from './prefs';
import usePlaybookAlerts from './usePlaybookAlerts';

const day = (ts) => (ts ? new Date(ts * 1000).toLocaleString('en-GB', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', timeZone: 'UTC' }) + ' UTC' : '—');

export default function PlaybookPanel({ symbol, data, strategy, onDone }) {
  const qc = useQueryClient();
  const pb = data?.playbook;
  const inst = (strategy?.instruments || []).find((i) => i.symbol === symbol);
  const [alertsOn, toggle] = usePlaybookAlerts(strategy);
  const [lots, setLots] = usePref(`lots:${symbol}`, inst?.lot_min ?? 0.1);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState(null);
  const [takenAt, setTakenAt] = useState(null);                 // the candle whose setup you took from here
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => { const id = setInterval(() => setNow(Date.now()), 20000); return () => clearInterval(id); }, []);
  const { data: sigs } = useQuery({ queryKey: qk('ww-signals', symbol), queryFn: () => wickwall.signals(symbol, 10).then((r) => r.data), refetchInterval: 60000 });
  const d = dp(symbol, data?.bars?.length ? data.bars[data.bars.length - 1].close : null);

  if (!pb) return <Card title="VOL PLAYBOOK v2" icon={Gauge}><p style={muted}><Loader2 size={13} className="spin" /> Loading…</p></Card>;
  if (pb.error) return <Card title="VOL PLAYBOOK v2" icon={Gauge}><p style={{ color: AMBER, fontSize: 13 }}>Could not run it on {symbol}: {pb.error}</p></Card>;
  const st = pb.setup;
  const last = pb.last_signal;
  const ageMin = last ? (now / 1000 - last.time) / 60 : null;
  const fresh = last && last.time === pb.bar_close && last.valid && last.taken && ageMin <= 30 && takenAt !== last.time;
  const dirCol = pb.direction === 'UP' ? GREEN : pb.direction === 'DOWN' ? RED : AMBER;
  const s = pb.stats || {};
  const on = alertsOn.includes(symbol);

  const take = async () => {
    if (!confirmOnLive(`${last.side} ${lots} ${symbol} at market (VOL PLAYBOOK setup)`)) return;
    setBusy(true); setMsg(null);
    try {
      const { data: out } = await wickwall.playbookOrder({ symbol, lots: +lots });
      setTakenAt(last.time);
      setMsg({ ok: true, text: `Placed #${(out.tickets || []).join(', #')}: stop ${fmt(last.sl, d)}, target ${fmt(last.tp, d)}.${(out.warnings || []).length ? ` ${out.warnings.join('; ')}` : ''}` });
      onDone?.();
      qc.invalidateQueries({ queryKey: qk('ww-positions') });
    } catch (e) { setMsg({ ok: false, text: errText(e) }); }
    setBusy(false);
  };

  return (
    <Card title={`VOL PLAYBOOK · ${symbol.replace(' Index', '')}`} icon={Gauge}
          right={<button className="btn btn-sm btn-secondary" onClick={() => toggle(symbol)} title="Telegram and site alerts for this index's setups">
            {on ? <Bell size={13} /> : <BellOff size={13} />} {on ? 'Alerts on' : 'Alerts off'}</button>}>
      <div style={{ fontSize: 13.5, lineHeight: 1.6 }}>
        <div><b>{st.name}</b></div>
        <div style={{ color: st.grade === 2 ? GREEN : AMBER, fontSize: 12.5 }}>{st.grade_note}</div>
        <div>Direction now: <b style={{ color: dirCol }}>{pb.direction}</b> <span style={muted}>· 4H candle closed {day(pb.bar_close)}</span></div>
      </div>

      <div style={{ marginTop: 10, padding: 10, borderRadius: 8, background: 'var(--bg-tertiary)', fontSize: 13 }}>
        {fresh ? (
          <>
            <div style={{ fontWeight: 700, color: last.side === 'BUY' ? GREEN : RED }}>Setup now: {last.side} at {fmt(last.entry, d)}</div>
            <div>Stop {fmt(last.sl, d)} · target {fmt(last.tp, d)} · out after {st.hold === 6 ? 'a day' : 'a week'}{st.be ? ' · breakeven at +1R' : ''}</div>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginTop: 8 }}>
              <span style={muted}>Lots</span>
              <input type="number" min={st.lot_min} step={st.lot_step} value={lots} onChange={(e) => setLots(e.target.value)} style={{ ...input, width: 90 }} />
              <button className="btn btn-sm btn-primary" style={{ background: last.side === 'BUY' ? GREEN : RED, borderColor: 'transparent', fontWeight: 700 }}
                      disabled={busy || !(+lots >= st.lot_min)} onClick={take}>
                {busy ? <Loader2 size={13} className="spin" /> : `${last.side} ${lots}`}</button>
            </div>
            <div style={{ ...muted, fontSize: 11.5, marginTop: 4 }}>Minimum lot {st.lot_min} (smaller is refused, not raised). One trade at a time on this index. Refused if price has gone through the stop or run 0.5R past the entry.</div>
          </>
        ) : (
          <div style={muted}>{last && takenAt === last.time ? 'You took this setup.' : last && last.time === pb.bar_close && last.valid && last.taken
            ? `The setup on this candle is ${Math.round(ageMin)} minutes old: it is taken only in the first 30 minutes after the candle closes.`
            : 'No setup on the candle that just closed.'}{' '}
            {last ? <>Last: <b>{last.side}</b> at {fmt(last.entry, d)} ({day(last.time)}){last.taken ? '' : ' — skipped, a trade was open'}.</> : ''}</div>
        )}
        {msg && <div style={{ color: msg.ok ? GREEN : RED, marginTop: 6 }}>{msg.text}</div>}
      </div>

      {pb.open && (
        <div style={{ marginTop: 10, fontSize: 13 }}>
          <span style={muted}>The script's trade now: </span>
          <b style={{ color: pb.open.side === 'BUY' ? GREEN : RED }}>{pb.open.side}</b> from {fmt(pb.open.entry, d)} ({day(pb.open.time)}),
          stop {fmt(pb.open.stop, d)}{pb.open.be_done ? ' (breakeven)' : ''}, target {fmt(pb.open.tgt, d)}, ends {day(pb.open.exit_by)}
        </div>
      )}

      <div style={{ marginTop: 10, fontSize: 12.5 }}>
        <div style={muted}>This chart's history (TradingView's 4H candles, the script's one-at-a-time book, after the spread):</div>
        {s.trades ? (
          <div><b>{s.trades}</b> trades · <b>{s.win_rate}%</b> won · <b style={{ color: s.total_r >= 0 ? GREEN : RED }}>{s.total_r >= 0 ? '+' : ''}{s.total_r}R</b> · max drawdown {s.max_dd_r}R · {s.per_week} a week</div>
        ) : <div style={muted}>No trades on the history loaded.</div>}
        {(pb.recent || []).length > 0 && (
          <div style={{ overflowX: 'auto', marginTop: 6 }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
              <thead><tr style={muted}>{['Entry', 'Side', 'In', 'Out', 'How', 'R'].map((h) => <th key={h} style={{ textAlign: 'left', padding: 3 }}>{h}</th>)}</tr></thead>
              <tbody>
                {pb.recent.map((x, i) => (
                  <tr key={i} style={{ borderTop: '1px solid var(--border)' }}>
                    <td style={{ padding: 3 }}>{day(x.entry_time).replace(' UTC', '')}</td>
                    <td style={{ color: x.side === 'BUY' ? GREEN : RED }}>{x.side}</td>
                    <td>{fmt(x.entry, d)}</td><td>{fmt(x.exit, d)}</td><td>{x.how}</td>
                    <td style={{ color: x.r >= 0 ? GREEN : RED }}>{x.r >= 0 ? '+' : ''}{x.r.toFixed(2)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
      {(sigs || []).length > 0 && (
        <div style={{ marginTop: 8, fontSize: 12, ...muted }}>Alerted here: {(sigs || []).slice(0, 4).map((x) => `${x.side} ${fmt(x.entry, d)} (${day(x.time)})`).join(' · ')}</div>
      )}
      <div style={{ ...muted, fontSize: 11.5, marginTop: 8 }}>Areas to act on with a stop, not certainties. The same setup and levels as the VOL PLAYBOOK v2 script on TradingView.</div>
    </Card>
  );
}

export function PlaybookAlertsList({ strategy }) {
  const [on, toggle] = usePlaybookAlerts(strategy);
  return (
    <div style={{ display: 'grid', gap: 2, maxHeight: 220, overflowY: 'auto' }}>
      {(strategy?.instruments || []).map((i) => (
        <label key={i.symbol} style={{ display: 'flex', gap: 6, alignItems: 'center', fontSize: 12.5 }} title={i.rules?.[0]}>
          <input type="checkbox" style={{ width: 'auto' }} checked={on.includes(i.symbol)} onChange={() => toggle(i.symbol)} />
          <span>{i.label}</span>
          <span style={{ color: i.grade === 2 ? GREEN : i.grade === 1 ? AMBER : RED, fontSize: 11 }}>{i.grade === 2 ? 'tested' : i.grade === 1 ? 'paper first' : 'not recommended'}</span>
        </label>
      ))}
    </div>
  );
}
