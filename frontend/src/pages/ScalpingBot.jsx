/**
 * Scalping Bot — an always-on stop grid on the NEWS MT5 account (shared with News Trading), never this server's
 * trading account.
 *
 * Buy stops above and sell stops below the price; every fill carries its stop and the stop trails the price. When a
 * side has been taken out (its positions closed) only that side is laid again at the new price ("re-open side"), so
 * both sides always have orders. It stands aside around news: from 2 minutes before News Trading lays its grid until
 * that release is over (which can be well before its 30 minutes), everything of the scalper is closed and removed.
 *
 * Paper mode runs the same rules on the live prices and sends nothing. Live sends orders to the news account.
 *
 * Gold and Deriv synthetic indices: "Load a tested setup" fills the form with the researched settings (gold's grid
 * research, the four synthetics that passed the 2026 tick test). Synthetics trade 24/7 and by default keep trading
 * through US news; "Re-lay the unfilled grid" stops a 24/7 index leaving the grid behind the price.
 */
import React, { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Zap, Radio, Save, Play, BookOpen, Settings2, Loader2 } from 'lucide-react';
import { scalper } from '../services/api';
import { qk, confirmOnLive } from '../services/servers';
import ClosePositions from '../components/ClosePositions';
import ScalperBacktest from '../components/ScalperBacktest';

const money = (v, d = 2) => (v == null || Number.isNaN(v) ? '—'
  : `${v < 0 ? '−' : ''}$${Math.abs(v).toLocaleString('en-US', { maximumFractionDigits: d, minimumFractionDigits: d })}`);
const signed = (v) => (v == null ? '—' : `${v > 0 ? '+' : ''}${money(v)}`);
const tone = (v) => (v == null ? undefined : v > 0 ? 'var(--green)' : v < 0 ? 'var(--red)' : undefined);
const when = (iso) => (iso ? new Date(iso).toLocaleString('en-GB', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '—');
const muted = { color: 'var(--text-secondary, #8b949e)' };
const input = { padding: '5px 8px', background: 'var(--bg-tertiary)', border: '1px solid var(--border)', borderRadius: 6, color: 'var(--text-primary)', fontSize: 13 };
const REASON = { trail: 'trailing stop', stop: 'stop loss', hand: 'closed by hand', flat: 'closed by the bot', stopout: 'stop-out' };

function Section({ title, icon: Icon, note, right, children }) {
  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 12, flexWrap: 'wrap' }}>
        <h3 className="card-title" style={{ margin: 0, display: 'flex', alignItems: 'center', gap: 8 }}>{Icon && <Icon size={16} />}{title}</h3>
        {right}
      </div>
      {note && <p style={{ ...muted, fontSize: 13.5, lineHeight: 1.5, margin: '6px 0 12px', maxWidth: 1000 }}>{note}</p>}
      {children}
    </div>
  );
}

function Kpi({ label, value, color, sub }) {
  return (
    <div className="metric-card">
      <div className="metric-label">{label}</div>
      <div className="metric-value" style={{ color }}>{value}</div>
      {sub && <div style={{ ...muted, fontSize: 12, marginTop: 2 }}>{sub}</div>}
    </div>
  );
}

function Field({ label, hint, children }) {
  return (
    <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12.5 }} title={hint}>
      <span style={muted}>{label}</span>
      {children}
    </label>
  );
}

function Num({ value, onChange, step = 'any', width = 100 }) {
  return <input type="number" step={step} value={value ?? ''} style={{ ...input, width }}
                onChange={(e) => onChange(e.target.value === '' ? null : Number(e.target.value))} />;
}

function Table({ head, rows }) {
  const th = { padding: '6px 10px', textAlign: 'right', whiteSpace: 'nowrap', ...muted, fontWeight: 500, borderBottom: '1px solid var(--border)', position: 'sticky', top: 0, background: 'var(--bg-secondary)' };
  const td = { padding: '5px 10px', textAlign: 'right', whiteSpace: 'nowrap', borderBottom: '1px solid var(--border)', fontVariantNumeric: 'tabular-nums' };
  return (
    <div style={{ overflow: 'auto', maxHeight: 460, border: '1px solid var(--border)', borderRadius: 8 }}>
      <table style={{ borderCollapse: 'collapse', width: '100%', fontSize: 13 }}>
        <thead><tr>{head.map((h, i) => <th key={i} style={i === 0 ? { ...th, textAlign: 'left' } : th}>{h}</th>)}</tr></thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>
              {r.map((c, j) => {
                const cell = c && typeof c === 'object' && !React.isValidElement(c) ? c : { v: c };
                return <td key={j} style={{ ...td, ...(j === 0 ? { textAlign: 'left' } : {}), color: cell.c }}>{cell.v}</td>;
              })}
            </tr>
          ))}
          {!rows.length && <tr><td colSpan={head.length} style={{ ...td, textAlign: 'center', ...muted }}>Nothing yet</td></tr>}
        </tbody>
      </table>
    </div>
  );
}

const STATE_COLOR = { trading: 'var(--green)', waiting: 'var(--yellow)', paused: 'var(--yellow)', off: 'var(--text-secondary)', error: 'var(--red)', blocked: 'var(--red)' };

export default function ScalpingBot() {
  const qc = useQueryClient();
  const st = useQuery({ queryKey: qk('scalper', 'status'), queryFn: () => scalper.status().then((r) => r.data), refetchInterval: 2000 });
  const cfg = useQuery({ queryKey: qk('scalper', 'settings'), queryFn: () => scalper.settings().then((r) => r.data) });
  const [modeSel, setMode] = useState(null);
  const mode = modeSel ?? (st.data?.live ? 'live' : 'paper');
  const tr = useQuery({ queryKey: qk('scalper', 'trades', mode), queryFn: () => scalper.trades(mode).then((r) => r.data), refetchInterval: 5000 });
  const [edits, setRules] = useState(null);           // the form; until edited, the saved settings
  const rules = edits ?? cfg.data?.rules ?? null;
  const [msg, setMsg] = useState('');
  const [saving, setSaving] = useState(false);
  const [preset, setPreset] = useState('');
  const presets = cfg.data?.presets || {};
  const loadPreset = (k) => {
    setPreset(k);
    const p = presets[k];
    if (!p) return;
    setRules((r) => ({ ...(r ?? cfg.data?.rules), ...p.rules, live: (r ?? cfg.data?.rules)?.live ?? false }));
    setMsg(`Loaded "${p.label}" - check it, then Save`);
  };

  const s = st.data;
  const e = s?.engine || {};
  const t = s?.terminal || {};
  const res = s?.results || {};
  const set = (k, v) => setRules((r) => ({ ...(r ?? cfg.data?.rules), [k]: v }));

  const save = async (patch = {}) => {
    setMsg(''); setSaving(true);
    try {
      const body = { rules: { ...rules, ...(patch.rules || {}) } };
      if (patch.enabled !== undefined) body.enabled = patch.enabled;
      const r = await scalper.save(body);
      setRules(r.data.rules);
      setMsg(patch.enabled === true ? 'Turned on' : patch.enabled === false ? 'Turned off: everything of the scalper is closed' : 'Saved');
      qc.invalidateQueries({ queryKey: qk('scalper') });
    } catch (err) { setMsg(err?.response?.data?.detail || err.message); }
    setSaving(false);
  };
  const toggle = () => {
    const on = !s?.enabled;
    if (on && rules?.live && !confirmOnLive('Turn the Scalping Bot on LIVE (it trades the news account)')) return;
    save({ enabled: on });
  };
  const setLive = (live) => {
    if (live && s?.enabled && !confirmOnLive('Switch the Scalping Bot to LIVE trading on the news account')) return;
    set('live', live);
    save({ rules: { live } });
  };

  const positions = e.positions || [];
  const float = positions.reduce((a, p) => a + (p.profit || 0), 0);
  const rows = (tr.data?.trades || []).map((x) => [when(x.close_time), x.side, x.lots, x.open_price, x.close_price ?? '—',
    REASON[x.reason] || x.reason, { v: signed(x.pnl), c: tone(x.pnl) }]);

  return (
    <div className="page">
      <div className="page-header">
        <h1 className="page-title" style={{ display: 'flex', alignItems: 'center', gap: 10 }}><Zap size={22} /> Scalping Bot</h1>
      </div>
      <p style={{ ...muted, fontSize: 13.5, lineHeight: 1.5, maxWidth: 1000, marginTop: 0 }}>
        An always-on stop grid on the <b>news MT5 account</b> (the same account as News Trading, never this server's
        trading account). Both sides always hold stop orders; when a side's positions have closed, that side alone is
        laid again at the new price. It stands aside around news: everything of the scalper is closed from 2 minutes
        before News Trading lays its grid until that release is over, then it starts again. It trades gold and the
        Deriv synthetic indices (24/7, not moved by US news) - load a tested setup below.
      </p>

      <div className="metrics-grid" style={{ marginBottom: 12 }}>
        <Kpi label="State" value={e.state || '—'} color={STATE_COLOR[e.state]} sub={e.reason} />
        <Kpi label="Mode" value={s ? (s.live ? 'LIVE' : 'Paper') : '—'} color={s?.live ? 'var(--green)' : 'var(--blue)'}
             sub={s?.live ? (t.login ? `news account ${t.login} · ${t.demo ? 'DEMO' : 'REAL MONEY'}` : 'news account not logged in') : `paper balance ${money(s?.paper_balance)}`} />
        <Kpi label="Today" value={signed(res.today?.pnl)} color={tone(res.today?.pnl)} sub={`${res.today?.trades ?? 0} trades${res.today?.win_rate != null ? ` · ${res.today.win_rate}% won` : ''}`} />
        <Kpi label="This week" value={signed(res.week?.pnl)} color={tone(res.week?.pnl)} sub={`${res.week?.trades ?? 0} trades`} />
        <Kpi label="All time" value={signed(res.all?.pnl)} color={tone(res.all?.pnl)} sub={`${res.all?.trades ?? 0} trades${res.all?.win_rate != null ? ` · ${res.all.win_rate}% won` : ''}`} />
        <Kpi label="Open now" value={`${positions.length} pos · ${(e.orders?.B ?? 0) + (e.orders?.S ?? 0)} orders`} color={tone(float)}
             sub={`floating ${signed(float)} · ${e.orders?.B ?? 0} buy / ${e.orders?.S ?? 0} sell stops`} />
      </div>

      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginBottom: 16 }}>
        <button className={`btn btn-sm ${s?.enabled ? 'btn-secondary' : 'btn-primary'}`} disabled={saving || !rules} onClick={toggle}>
          <Radio size={14} /> {s?.enabled ? 'Turn the scalper off' : 'Turn the scalper on'}
        </button>
        <div style={{ display: 'flex', border: '1px solid var(--border)', borderRadius: 6, overflow: 'hidden' }}>
          <button className={`btn btn-sm ${!rules?.live ? 'btn-primary' : 'btn-secondary'}`} style={{ borderRadius: 0 }} disabled={saving || !rules} onClick={() => setLive(false)}>Paper</button>
          <button className={`btn btn-sm ${rules?.live ? 'btn-primary' : 'btn-secondary'}`} style={{ borderRadius: 0 }} disabled={saving || !rules} onClick={() => setLive(true)}>Live trading</button>
        </div>
        {e.hand_paused && (
          <button className="btn btn-sm btn-primary" onClick={async () => { await scalper.resume(); qc.invalidateQueries({ queryKey: qk('scalper') }); }}>
            <Play size={14} /> Resume
          </button>
        )}
        {saving && <Loader2 size={14} className="spin" />}
        {msg && <span style={{ fontSize: 13, ...muted }}>{msg}</span>}
      </div>

      {rules && (
        <Section title="Settings" icon={Settings2}
                 note="Defaults are the best always-on grid of the December research on Deriv's gold ticks: 20 flat levels of 0.01, $1.68 apart, a $6.72 trailing stop, re-open the side that was taken out, New York hours 12-21 UTC. Distances are in the instrument's own price (index points on synthetics). Synthetic setups come from the 2026 tick test (every tick, 1 Jan-18 Dec, Deriv minimum lot)."
                 right={<button className="btn btn-sm btn-primary" disabled={saving} onClick={() => save()}><Save size={14} /> Save</button>}>
          {Object.keys(presets).length > 0 && (
            <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', marginBottom: 12 }}>
              <Field label="Load a tested setup">
                <select value={preset} style={{ ...input, minWidth: 280 }} onChange={(x) => loadPreset(x.target.value)}>
                  <option value="">Choose…</option>
                  {Object.entries(presets).map(([k, p]) => <option key={k} value={k}>{p.label}</option>)}
                </select>
              </Field>
              {preset && presets[preset] && <span style={{ ...muted, fontSize: 12.5, maxWidth: 620 }}>{presets[preset].note}</span>}
            </div>
          )}
          <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap' }}>
            <Field label="Symbol"><input style={{ ...input, width: 120 }} value={rules.symbol} onChange={(x) => set('symbol', x.target.value)} /></Field>
            <Field label="After a side is taken out" hint="reopen: only that side is laid again at the new price (the research's winner); both: the other side's unfilled orders move with it">
              <select value={rules.mode} style={input} onChange={(x) => set('mode', x.target.value)}>
                <option value="reopen">Re-open that side</option><option value="both">Re-centre both sides</option>
              </select>
            </Field>
            <Field label="Levels per side"><Num value={rules.levels} onChange={(x) => set('levels', x)} step={1} width={70} /></Field>
            <Field label="Lot per level"><Num value={rules.lot} onChange={(x) => set('lot', x)} step={0.01} width={80} /></Field>
            <Field label="Step"><Num value={rules.step} onChange={(x) => set('step', x)} width={80} /></Field>
            <Field label="First level from price"><Num value={rules.first_offset} onChange={(x) => set('first_offset', x)} width={80} /></Field>
            <Field label="Initial stop"><Num value={rules.initial_sl} onChange={(x) => set('initial_sl', x)} width={80} /></Field>
            <Field label="Trailing distance"><Num value={rules.trail_distance} onChange={(x) => set('trail_distance', x)} width={80} /></Field>
            <Field label="Trail from profit"><Num value={rules.trail_start} onChange={(x) => set('trail_start', x)} width={80} /></Field>
            <Field label="Trail step"><Num value={rules.trail_step} onChange={(x) => set('trail_step', x)} width={80} /></Field>
            <Field label="Session (UTC hours)" hint="new orders only between these hours; start = end means all day">
              <span style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
                <Num value={rules.session_start_utc} onChange={(x) => set('session_start_utc', x)} step={1} width={60} /> to
                <Num value={rules.session_end_utc} onChange={(x) => set('session_end_utc', x)} step={1} width={60} />
              </span>
            </Field>
            <Field label="Max spread"><Num value={rules.max_spread} onChange={(x) => set('max_spread', x)} width={80} /></Field>
            <Field label="Daily loss limit (%)" hint="close everything for the day once today's result is this share of the day's start balance (0 = off)"><Num value={rules.daily_loss_pct} onChange={(x) => set('daily_loss_pct', x)} width={80} /></Field>
            <Field label="Live: minimum balance"><Num value={rules.min_balance} onChange={(x) => set('min_balance', x)} width={80} /></Field>
            <Field label="Re-open delay (s)" hint="wait this long after a side is flat before laying it again"><Num value={rules.cooldown_s} onChange={(x) => set('cooldown_s', x)} step={1} width={70} /></Field>
            <Field label="A hand close" hint="a position you close yourself (desktop, mobile or web)">
              <select value={rules.pause_on_hand_close ? '1' : '0'} style={input} onChange={(x) => set('pause_on_hand_close', x.target.value === '1')}>
                <option value="0">Frees that side: laid again</option><option value="1">Pauses the bot until Resume</option>
              </select>
            </Field>
            <Field label="Re-lay the unfilled grid every (h)" hint="a side holding no position has its unfilled orders moved to the price every this many hours on the UTC clock (24 = at midnight); keeps a 24/7 index from leaving the grid behind. 0 = never">
              <Num value={rules.relay_hours} onChange={(x) => set('relay_hours', x)} step={1} width={70} />
            </Field>
            <Field label="Stand aside around US news" hint="auto: gold and FX yes, synthetic indices no (US news does not move them). While News Trading trades a release on this account the scalper always stands aside.">
              <select value={rules.news_aside || 'auto'} style={input} onChange={(x) => set('news_aside', x.target.value)}>
                <option value="auto">Auto (not on synthetics)</option><option value="on">Always</option><option value="off">Never</option>
              </select>
            </Field>
            <Field label="Paper: money per point per lot" hint="the paper book's contract: 100 on gold, 1 on the synthetic indices; live uses the broker's own">
              <Num value={rules.contract} onChange={(x) => set('contract', x)} width={80} />
            </Field>
            <Field label="News Trading off: aside from (min before)"><Num value={rules.news_before_min} onChange={(x) => set('news_before_min', x)} width={70} /></Field>
            <Field label="… to (min after)"><Num value={rules.news_after_min} onChange={(x) => set('news_after_min', x)} width={70} /></Field>
            <Field label="Paper balance"><Num value={rules.paper_balance} onChange={(x) => set('paper_balance', x)} width={90} /></Field>
            <Field label="Telegram alerts" hint="state changes only: news, session, limits, errors - and a summary of the closes">
              <select value={rules.notify === false ? '0' : '1'} style={input} onChange={(x) => set('notify', x.target.value === '1')}>
                <option value="1">On</option><option value="0">Off</option>
              </select>
            </Field>
            <Field label="Summary every (min)" hint="only sent when something closed (0 = no summaries)"><Num value={rules.notify_summary_min} onChange={(x) => set('notify_summary_min', x)} step={15} width={70} /></Field>
          </div>
        </Section>
      )}

      <ScalperBacktest rules={rules} />

      <Section title="Open positions" icon={Zap}
               note="Close from here instead of waiting on MT5. A close from here counts as a close by hand: the bot lays that side again (or pauses, if set to).">
        <div style={{ marginBottom: 10 }}>
          <ClosePositions scopes={[['scalper', 'Scalper positions'], ['bots', 'Scalper + News'], ['account', 'Everything on the news account']]}
                          call={scalper.close} onDone={() => qc.invalidateQueries({ queryKey: qk('scalper') })}
                          counts={{ all: positions.length, profit: positions.filter((p) => p.profit > 0).length, loss: positions.filter((p) => p.profit < 0).length,
                                    buy: positions.filter((p) => p.side === 'B').length, sell: positions.filter((p) => p.side === 'S').length }} />
        </div>
        <Table head={['Opened', 'Side', 'Lots', 'Entry', 'Stop', 'Floating']}
               rows={positions.map((p) => [when(p.open_time), p.side === 'B' ? 'BUY' : 'SELL', p.lots, p.open, p.sl, { v: signed(p.profit), c: tone(p.profit) }])} />
      </Section>

      <Section title="Trades" icon={BookOpen}
               right={<select value={mode} style={input} onChange={(x) => setMode(x.target.value)}><option value="paper">Paper</option><option value="live">Live</option></select>}
               note="Every closed position. Live trades also appear in the Journal under Scalper.">
        <Table head={['Closed', 'Side', 'Lots', 'Entry', 'Exit', 'How', 'Result']} rows={rows} />
      </Section>

      <Section title="Activity" icon={Radio}>
        <div style={{ fontFamily: 'monospace', fontSize: 12.5, maxHeight: 260, overflow: 'auto' }}>
          {[...(e.log || [])].reverse().map((l, i) => <div key={i}><span style={muted}>{when(l.t)}</span> {l.what}</div>)}
          {!(e.log || []).length && <div style={muted}>Nothing yet</div>}
        </div>
      </Section>
    </div>
  );
}
