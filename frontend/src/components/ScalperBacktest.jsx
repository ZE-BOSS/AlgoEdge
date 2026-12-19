/**
 * Backtest the Scalping Bot, News Trading, or both together on ONE balance (they share the news account live).
 * Together = the scalper stands aside from 2 minutes before each release's grid until that release is over, and
 * News Trading sizes each release from the balance at that moment. backend/scalper/backtest.py.
 */
import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { FlaskConical, Play, Loader2, Trash2 } from 'lucide-react';
import { ResponsiveContainer, LineChart, Line, XAxis, YAxis, Tooltip, CartesianGrid, Legend } from 'recharts';
import { scalper } from '../services/api';
import { qk } from '../services/servers';

const money = (v, d = 2) => (v == null || Number.isNaN(v) ? '—'
  : `${v < 0 ? '−' : ''}$${Math.abs(v).toLocaleString('en-US', { maximumFractionDigits: d, minimumFractionDigits: d })}`);
const signed = (v) => (v == null ? '—' : `${v > 0 ? '+' : ''}${money(v)}`);
const tone = (v) => (v == null ? undefined : v > 0 ? 'var(--green)' : v < 0 ? 'var(--red)' : undefined);
const muted = { color: 'var(--text-secondary, #8b949e)' };
const input = { padding: '5px 8px', background: 'var(--bg-tertiary)', border: '1px solid var(--border)', borderRadius: 6, color: 'var(--text-primary)', fontSize: 13 };
const daysAgo = (n) => new Date(Date.now() - n * 86400000).toISOString().slice(0, 10);
const COLORS = { scalper: '#2563eb', news: '#d97706', together: '#059669' };
const NAMES = { scalper: 'Scalper alone', news: 'News alone', together: 'Both on one account' };

function Field({ label, hint, children }) {
  return <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12.5 }} title={hint}><span style={muted}>{label}</span>{children}</label>;
}

function Card({ k, s }) {
  if (!s) return null;
  return (
    <div className="metric-card" style={{ minWidth: 230, borderTop: `3px solid ${COLORS[k]}` }}>
      <div className="metric-label">{NAMES[k]}</div>
      <div className="metric-value" style={{ color: tone(s.net) }}>{signed(s.net)} <span style={{ fontSize: 14 }}>({s.return_pct > 0 ? '+' : ''}{s.return_pct}%)</span></div>
      <div style={{ ...muted, fontSize: 12.5, lineHeight: 1.6, marginTop: 4 }}>
        {money(s.start, 0)} → {money(s.end)}<br />
        max drawdown {money(s.max_dd)} ({s.max_dd_pct}%){s.max_dd_open != null ? ` · open ${money(s.max_dd_open)}` : ''}<br />
        {s.trades} {k === 'news' ? 'releases' : 'trades'} · {s.win_rate ?? '—'}% won · PF {s.profit_factor ?? '—'}<br />
        best day {signed(s.best_day)} · worst day {signed(s.worst_day)}<br />
        {k === 'together' && <>scalper {signed(s.scalper_part)} · news {signed(s.news_part)}<br /></>}
        {s.blown && <b style={{ color: 'var(--red)' }}>Account wiped out on {s.blown_at?.slice(0, 10)}</b>}
      </div>
    </div>
  );
}

export default function ScalperBacktest({ rules }) {
  const qc = useQueryClient();
  const [form, setForm] = useState({ what: 'together', start: daysAgo(30), end: daysAgo(1), balance: 500, lot: null, slippage: 0.05, news_risk_pct: null });
  const [job, setJob] = useState(null);
  const [shown, setShown] = useState(null);
  const [err, setErr] = useState('');
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }));
  const jq = useQuery({ queryKey: qk('scalper', 'btjob', job), queryFn: () => scalper.backtestJob(job).then((r) => r.data), enabled: !!job,
                        refetchInterval: (q) => (q.state.data?.status === 'running' || !q.state.data ? 1500 : false) });
  const running = !!job && (!jq.data || jq.data.status === 'running');
  const list = useQuery({ queryKey: qk('scalper', 'backtests', jq.data?.result_id), queryFn: () => scalper.backtests().then((r) => r.data.backtests) });
  const showId = shown || (jq.data?.status === 'done' ? jq.data.result_id : null);
  const rep = useQuery({ queryKey: qk('scalper', 'bt', showId), queryFn: () => scalper.backtestGet(showId).then((r) => r.data), enabled: !!showId });
  const run = async () => {
    setErr(''); setShown(null);
    try {
      const body = { ...form, rules };
      if (!body.lot) delete body.lot;
      if (!body.news_risk_pct) delete body.news_risk_pct;
      setJob((await scalper.backtest(body)).data.job_id);
    } catch (e) { setErr(e?.response?.data?.detail || e.message); }
  };
  const r = rep.data;
  const keys = ['scalper', 'news', 'together'].filter((k) => r?.[k]);
  const byDay = {};
  keys.forEach((k) => (r[k].curve || []).forEach(([d, e]) => { byDay[d] = { ...(byDay[d] || { d }), [k]: e }; }));
  const chart = Object.values(byDay).sort((a, b) => a.d.localeCompare(b.d));
  // carry each series forward over days it did not trade
  const last = {};
  chart.forEach((row) => keys.forEach((k) => { if (row[k] == null) row[k] = last[k] ?? r[k].start; last[k] = row[k]; }));
  const months = [...new Set(keys.flatMap((k) => Object.keys(r[k].months || {})))].sort();
  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <h3 className="card-title" style={{ margin: 0, display: 'flex', alignItems: 'center', gap: 8 }}><FlaskConical size={16} />Backtest: scalper, news, or both together</h3>
      <p style={{ ...muted, fontSize: 13.5, lineHeight: 1.5, margin: '6px 0 12px', maxWidth: 1000 }}>
        The scalper on this server's own ticks of the symbol above - gold or a synthetic index - with the settings above (saved or not); News Trading on every past release in the period
        with its saved settings. <b>Together</b> runs both on one balance the way they share the news account live: the scalper closes
        everything 2 minutes before each release's grid and trades again once the release is over; each release is sized from the
        balance at that moment. A balance that reaches zero stops the test. First runs fetch ticks from MT5 (a few seconds per day), later runs reuse them.
      </p>
      <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'flex-end' }}>
        <Field label="Test">
          <select value={form.what} style={input} onChange={(e) => set('what', e.target.value)}>
            <option value="together">Both together (and each alone)</option><option value="scalper">Scalper only</option><option value="news">News only</option>
          </select>
        </Field>
        <Field label="From"><input type="date" style={input} value={form.start} onChange={(e) => set('start', e.target.value)} /></Field>
        <Field label="To"><input type="date" style={input} value={form.end} onChange={(e) => set('end', e.target.value)} /></Field>
        <Field label="Capital ($)"><input type="number" style={{ ...input, width: 100 }} value={form.balance} onChange={(e) => set('balance', Number(e.target.value))} /></Field>
        <Field label="Scalper lot per level" hint="blank = the settings' lot"><input type="number" step="0.01" style={{ ...input, width: 90 }} value={form.lot ?? ''} placeholder={rules?.lot} onChange={(e) => set('lot', e.target.value === '' ? null : Number(e.target.value))} /></Field>
        <Field label="News: account share at risk (%)" hint="blank = News Trading's saved sizing"><input type="number" style={{ ...input, width: 90 }} value={form.news_risk_pct ?? ''} placeholder="saved" onChange={(e) => set('news_risk_pct', e.target.value === '' ? null : Number(e.target.value))} /></Field>
        <Field label="Scalper slippage" hint="price units worse on every fill and every stop"><input type="number" step="0.01" style={{ ...input, width: 80 }} value={form.slippage} onChange={(e) => set('slippage', Number(e.target.value))} /></Field>
        <button className="btn btn-primary" disabled={running} onClick={run}>
          {running ? <Loader2 size={14} className="spin" /> : <Play size={14} />} {running ? `${jq.data?.stage || 'Starting'} ${jq.data?.pct ?? 0}%` : 'Run backtest'}
        </button>
        {(err || jq.data?.error) && <span style={{ color: 'var(--red)', fontSize: 13 }}>{err || jq.data.error}</span>}
      </div>
      {r && (
        <div style={{ marginTop: 16 }}>
          <div style={{ ...muted, fontSize: 12.5, marginBottom: 8 }}>{r.start?.slice(0, 10)} to {r.end?.slice(0, 10)} · capital {money(r.balance, 0)} · scalper lot {r.lot}</div>
          <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', marginBottom: 12 }}>{keys.map((k) => <Card key={k} k={k} s={r[k]} />)}</div>
          {chart.length > 1 && (
            <div style={{ height: 280 }}>
              <ResponsiveContainer>
                <LineChart data={chart}>
                  <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" />
                  <XAxis dataKey="d" tick={{ fontSize: 10 }} />
                  <YAxis tick={{ fontSize: 10 }} domain={['auto', 'auto']} />
                  <Tooltip formatter={(v) => money(v)} contentStyle={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)' }} />
                  <Legend />
                  {keys.map((k) => <Line key={k} dataKey={k} name={NAMES[k]} stroke={COLORS[k]} dot={false} strokeWidth={2} />)}
                </LineChart>
              </ResponsiveContainer>
            </div>
          )}
          {months.length > 0 && (
            <table style={{ borderCollapse: 'collapse', fontSize: 13, marginTop: 10 }}>
              <thead><tr><th style={{ textAlign: 'left', padding: '4px 10px', ...muted }}>Month</th>{keys.map((k) => <th key={k} style={{ padding: '4px 10px', ...muted, textAlign: 'right' }}>{NAMES[k]}</th>)}</tr></thead>
              <tbody>{months.map((m) => <tr key={m}><td style={{ padding: '4px 10px' }}>{m}</td>{keys.map((k) => <td key={k} style={{ padding: '4px 10px', textAlign: 'right', color: tone(r[k].months?.[m]) }}>{signed(r[k].months?.[m])}</td>)}</tr>)}</tbody>
            </table>
          )}
          {r.scalper?.by_reason && (
            <div style={{ ...muted, fontSize: 12.5, marginTop: 8 }}>
              Scalper closes: {Object.entries(r.scalper.by_reason).map(([k, v]) => `${k} ${v.n} (${signed(v.pnl)})`).join(' · ')} · most open at once {r.scalper.max_open}
            </div>
          )}
        </div>
      )}
      {(list.data || []).length > 0 && (
        <div style={{ marginTop: 14 }}>
          <div style={{ ...muted, fontSize: 12.5, marginBottom: 4 }}>Saved backtests</div>
          {list.data.map((b) => (
            <div key={b.id} style={{ display: 'flex', gap: 10, alignItems: 'center', fontSize: 13, padding: '2px 0' }}>
              <a href="#" onClick={(e) => { e.preventDefault(); setShown(b.id); }}>{b.created_at?.slice(0, 16).replace('T', ' ')}</a>
              <span style={muted}>{b.what} · {money(b.balance, 0)} · {b.start?.slice(0, 10)} → {b.end?.slice(0, 10)}</span>
              {['scalper', 'news', 'together'].filter((k) => b.net?.[k] != null).map((k) => <span key={k} style={{ color: tone(b.net[k]) }}>{k} {signed(b.net[k])}</span>)}
              <button className="btn btn-sm btn-secondary" onClick={() => scalper.backtestRemove(b.id).then(() => qc.invalidateQueries({ queryKey: qk('scalper', 'backtests') }))}><Trash2 size={12} /></button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
