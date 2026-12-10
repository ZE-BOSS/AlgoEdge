/**
 * News Trading — a pending-order grid around high-impact USD releases (NFP, CPI, FOMC, PPI, GDP ...), on gold,
 * Nasdaq and the USD pairs, run on its OWN MT5 account: never this server's trading account.
 *
 * Before each release the grid goes in (buy stops above, sell stops below, lots growing away from the price), the
 * stops trail the price as fast as the terminal allows, unfilled orders are removed and everything is flat a set
 * time after the release. Settings, the calendar, backtests on the broker's real ticks and the journal of every
 * release live here.
 *
 * Server: backend/api/routes/news.py, backend/news/*.
 */
import React, { useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Newspaper, Play, Square, Save, Plus, Trash2, Loader2, FlaskConical, CalendarClock, BookOpen, Settings2, Radio, KeyRound,
} from 'lucide-react';
import {
  ResponsiveContainer, ComposedChart, Bar, Line, XAxis, YAxis, Tooltip, CartesianGrid, Cell, ReferenceLine,
} from 'recharts';
import { news } from '../services/api';
import ClosePositions from '../components/ClosePositions';
import { qk } from '../services/servers';

const KIND_HELP = {
  ALL: 'every high-impact USD release', NFP: 'Non-farm payrolls', CPI: 'Consumer prices', FOMC: 'Fed rate decision',
  PPI: 'Producer prices', GDP: 'GDP', RETAIL: 'Retail sales', PCE: 'PCE prices', ISM: 'ISM PMIs', JOLTS: 'Job openings',
  CLAIMS: 'Jobless claims', OTHER: 'other high-impact USD', CUSTOM: 'added by hand',
};
const money = (v, d = 2) => (v == null || Number.isNaN(v) ? '—'
  : `${v < 0 ? '−' : ''}$${Math.abs(v).toLocaleString('en-US', { maximumFractionDigits: d, minimumFractionDigits: d })}`);
const signed = (v, d = 2) => (v == null ? '—' : `${v > 0 ? '+' : ''}${money(v, d)}`);
const pct = (v) => (v == null ? '—' : `${v > 0 ? '+' : ''}${Number(v).toFixed(1)}%`);
const tone = (v) => (v == null ? undefined : v > 0 ? 'var(--green)' : v < 0 ? 'var(--red)' : undefined);
const when = (iso) => (iso ? new Date(iso).toLocaleString('en-GB', { weekday: 'short', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—');
const muted = { color: 'var(--text-secondary, #8b949e)' };

function Section({ title, icon: Icon, note, right, children }) {
  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 12, flexWrap: 'wrap' }}>
        <h3 className="card-title" style={{ margin: 0, display: 'flex', alignItems: 'center', gap: 8 }}>
          {Icon && <Icon size={16} />}{title}
        </h3>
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

function Table({ head, rows, maxHeight = 460, onRow }) {
  const th = { padding: '6px 10px', textAlign: 'right', whiteSpace: 'nowrap', ...muted, fontWeight: 500, borderBottom: '1px solid var(--border)', position: 'sticky', top: 0, background: 'var(--bg-secondary)' };
  const td = { padding: '5px 10px', textAlign: 'right', whiteSpace: 'nowrap', borderBottom: '1px solid var(--border)', fontVariantNumeric: 'tabular-nums' };
  return (
    <div style={{ overflow: 'auto', maxHeight, border: '1px solid var(--border)', borderRadius: 8 }}>
      <table style={{ borderCollapse: 'collapse', width: '100%', fontSize: 13 }}>
        <thead><tr>{head.map((h, i) => <th key={i} style={i === 0 ? { ...th, textAlign: 'left' } : th}>{h}</th>)}</tr></thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} onClick={onRow ? () => onRow(i) : undefined} style={onRow ? { cursor: 'pointer' } : undefined}>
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

const input = { padding: '5px 8px', background: 'var(--bg-tertiary)', border: '1px solid var(--border)', borderRadius: 6, color: 'var(--text-primary)', fontSize: 13 };

function Field({ label, hint, children }) {
  return (
    <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12.5, minWidth: 150 }} title={hint}>
      <span style={muted}>{label}</span>
      {children}
    </label>
  );
}

function Num({ value, onChange, step = 'any', min, width = 110 }) {
  return <input type="number" step={step} min={min} value={value ?? ''} style={{ ...input, width }}
                onChange={(e) => onChange(e.target.value === '' ? null : Number(e.target.value))} />;
}

// a comma-separated list, kept as typed while editing and saved as a list when the field loses focus
function WordList({ value, onChange }) {
  return <WordListInput key={(value || []).join(', ')} value={value} onChange={onChange} />;
}

function WordListInput({ value, onChange }) {
  const [text, setText] = React.useState((value || []).join(', '));
  return <input style={{ ...input, width: 200 }} value={text} onChange={(e) => setText(e.target.value)}
                onBlur={() => onChange(text.split(',').map((x) => x.trim()).filter(Boolean))} />;
}

// the lot ladder, as the server computes it (backend/news/rules.py)
function multiples(levels, ladder, custom) {
  const n = Number(levels) || 0;
  if (ladder === 'flat') return Array(n).fill(1);
  if (ladder === 'double') return Array.from({ length: n }, (_, i) => 2 ** i);
  if (ladder === 'linear') return Array.from({ length: n }, (_, i) => i + 1);
  if (ladder === 'custom') {
    const c = (custom || []).map(Number).filter((x) => x > 0);
    const cc = c.length ? c : [1];
    return Array.from({ length: n }, (_, i) => cc[Math.min(i, cc.length - 1)]);
  }
  return Array.from({ length: n }, (_, i) => 2 ** Math.floor(i / 2));
}

// ── what is open on the news account, and the close buttons ─────────────────
const BOT_LABEL = { news: 'News', scalper: 'Scalper', manual: 'By hand', other: 'Other' };
function AccountPositions() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: qk('news', 'positions'), queryFn: () => news.positions('account').then((r) => r.data), refetchInterval: 2000, retry: false });
  const ps = q.data?.positions || [];
  const count = (f) => ps.filter(f).length;
  const counts = { all: ps.length, profit: count((p) => p.profit > 0), loss: count((p) => p.profit < 0),
                   buy: count((p) => p.side === 'BUY'), sell: count((p) => p.side === 'SELL') };
  return (
    <Section title={`Open on the news account${ps.length ? ` · ${ps.length} · floating ${signed(q.data?.floating)}` : ''}`} icon={Radio}
             note="Close from here instead of waiting on MT5: one trip to the terminal, most profitable first. News Trading treats these like closes by hand - it removes the release's pending orders and never re-arms it.">
      <ClosePositions scopes={[['news', 'News trading positions'], ['bots', 'News + Scalper'], ['account', 'Everything on the news account']]}
                      call={news.close} counts={counts} onDone={() => qc.invalidateQueries({ queryKey: qk('news') })} />
      {ps.length > 0 && (
        <div style={{ marginTop: 10 }}>
          <Table head={['Bot', 'Symbol', 'Side', 'Lots', 'Entry', 'Stop', 'Now', 'Floating']} maxHeight={260}
                 rows={ps.map((p) => [BOT_LABEL[p.bot] || p.bot, p.symbol, p.side, p.lots, p.open, p.sl || '—', p.price, { v: signed(p.profit), c: tone(p.profit) }])} />
        </div>
      )}
      {q.isError && <p style={{ ...muted, fontSize: 13 }}>The news terminal is not answering.</p>}
    </Section>
  );
}

// ── status bar ───────────────────────────────────────────────────────────────
function StatusPanel({ st, onToggle, saving }) {
  const qc = useQueryClient();
  const [msg, setMsg] = useState('');
  const t = st?.terminal || {};
  const active = st?.engine?.active || [];
  const next = st?.next_event;
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => { const h = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(h); }, []);
  const left = next ? Math.max(0, new Date(next.time).getTime() - now) : null;
  const fmtLeft = (ms) => {
    const s = Math.floor(ms / 1000); const d = Math.floor(s / 86400); const h = Math.floor((s % 86400) / 3600);
    const m = Math.floor((s % 3600) / 60); const ss = s % 60;
    return d ? `${d}d ${h}h ${m}m` : `${h}h ${m}m ${ss}s`;
  };
  const act = async (fn, okText) => {
    setMsg('');
    try { await fn(); setMsg(okText); qc.invalidateQueries({ queryKey: qk('news') }); } catch (e) { setMsg(e?.response?.data?.detail || e.message); }
  };
  return (
    <>
      <div className="metrics-grid" style={{ marginBottom: 12 }}>
        <Kpi label="News account" value={t.login ? `${t.login}` : (t.configured ? 'Not logged in' : 'Not set up')}
             color={t.connected ? undefined : (t.main_account ? 'var(--red)' : 'var(--yellow)')}
             sub={t.login ? `${t.server} · ${t.demo ? 'DEMO' : 'REAL MONEY'}${t.connected ? '' : ' · not connected'}` : (t.terminal ? `terminal ${t.terminal}` : '')} />
        <Kpi label="Balance" value={t.connected ? money(t.balance) : '—'} sub={t.connected ? `equity ${money(t.equity)} · 1:${t.leverage}` : ''} />
        <Kpi label="News trading" value={st?.enabled ? (st.dry_run ? 'On · dry run' : 'On · LIVE') : 'Off'}
             color={st?.enabled ? (st.dry_run ? 'var(--blue)' : 'var(--green)') : 'var(--text-secondary)'}
             sub={(st?.instruments || []).join(', ')} />
        <Kpi label="Next release" value={next ? fmtLeft(left) : '—'} sub={next ? `${next.kind} · ${when(next.time)}` : 'none selected in the next 45 days'} />
      </div>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginBottom: 12 }}>
        <button className={`btn btn-sm ${st?.enabled ? 'btn-secondary' : 'btn-primary'}`} disabled={saving} onClick={onToggle}>
          <Radio size={14} /> {st?.enabled ? 'Turn news trading off' : 'Turn news trading on'}
        </button>
        <button className="btn btn-sm btn-secondary" disabled={!t.connected || active.length > 0}
                title="A release starting one minute after the grid time, now: dry unless the news account is a DEMO account and dry run is off"
                onClick={() => act(() => news.test(), 'Test release scheduled: watch the panel below')}>
          <Play size={14} /> Test run now
        </button>
        {active.length > 0 && (
          <button className="btn btn-sm" style={{ background: 'var(--red)', color: '#fff' }}
                  onClick={() => window.confirm('Close every news position and remove every news order now?') && act(() => news.stop(), 'Stopping: everything is being closed')}>
            <Square size={14} /> Close everything now
          </button>
        )}
        {msg && <span style={{ fontSize: 13, ...muted }}>{msg}</span>}
      </div>
      {active.length > 0 && (
        <Section title="Trading now" icon={Radio}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: 12 }}>
            {active.map((a) => (
              <div key={a.run_id} className="card" style={{ margin: 0 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                  <b>{a.symbol}</b><span className={`badge ${a.dry ? 'badge-blue' : 'badge-green'}`}>{a.dry ? 'dry run' : 'live'} · {a.phase}</span>
                </div>
                <div style={{ ...muted, fontSize: 12.5, margin: '4px 0 8px' }}>{a.event?.kind} · {when(a.event?.time)}</div>
                <div style={{ fontSize: 13, display: 'flex', gap: 16, flexWrap: 'wrap' }}>
                  <span>buys {a.fills?.B ?? 0} · sells {a.fills?.S ?? 0}</span><span>stop moves {a.sl_moves}</span>
                  <span>lots open max {a.max_lots}</span><span style={{ color: tone(a.worst_float) }}>worst open {signed(a.worst_float)}</span>
                </div>
                <div style={{ marginTop: 8, maxHeight: 150, overflow: 'auto', fontFamily: 'var(--font-mono, monospace)', fontSize: 12 }}>
                  {(a.log || []).slice().reverse().map((l, i) => <div key={i}><span style={muted}>{l.t?.slice(11)}</span> {l.what}</div>)}
                </div>
              </div>
            ))}
          </div>
        </Section>
      )}
      <NewsAccount t={t} busyTrading={active.length > 0} />
    </>
  );
}

// ── the news MT5 account ─────────────────────────────────────────────────────
const SERVERS = ['Deriv-Demo', 'DerivSVG-Server', 'DerivSVG-Server-02', 'DerivSVG-Server-03', 'DerivBVI-Server', 'DerivBVI-Server-02'];

function NewsAccount({ t, busyTrading }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [f, setF] = useState({ login: '', password: '', server: '' });
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState(null);
  const showForm = open || (t.configured && !t.login);
  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setMsg(null);
    try {
      const r = await news.login({ login: Number(f.login), password: f.password, server: f.server.trim() });
      setMsg({ ok: true, text: `Logged in to ${r.data.login} on ${r.data.server}.` });
      setF({ login: '', password: '', server: '' }); setOpen(false);
      qc.invalidateQueries({ queryKey: qk('news') });
    } catch (err) { setMsg({ ok: false, text: err?.response?.data?.detail || err.message }); }
    setBusy(false);
  };
  const row = (k, v, color) => (
    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12, padding: '5px 0', borderBottom: '1px solid var(--border-color, rgba(255,255,255,.06))' }}>
      <span style={muted}>{k}</span><b style={{ color, textAlign: 'right' }}>{v}</b>
    </div>
  );
  const state = !t.configured ? ['Not set up on this server', 'var(--red)']
    : t.main_account ? ['Blocked: logged in to a MAIN account', 'var(--red)']
    : t.connected ? ['Connected', 'var(--green)']
    : t.login ? ['Logged in, not connected to the broker', 'var(--yellow)']
    : t.recovering ? ['Logging back in…', 'var(--yellow)'] : ['Not logged in', 'var(--yellow)'];
  return (
    <Section title="News MT5 account" icon={KeyRound}
             note="News trading runs on its own MT5 terminal with its own account, never this server's trading account. Log it in once here; AlgoEdge logs it back in by itself after a restart.">
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: 20 }}>
        <div>
          {row('Status', state[0], state[1])}
          {row('Terminal', t.terminal ? `${t.terminal} (its own Wine prefix and bridge)` : '—')}
          {row('Account', t.login ? `${t.login}${t.name ? ` · ${t.name}` : ''}` : '—')}
          {row('Server', t.server || '—')}
          {row('Type', t.login ? (t.demo ? 'Demo' : 'Real money') : '—', t.login && !t.demo ? 'var(--yellow)' : undefined)}
          {row('Balance / equity', t.login ? `${money(t.balance)} / ${money(t.equity)}` : '—')}
          {row('Leverage', t.leverage ? `1:${t.leverage}` : '—')}
          {row('Saved login', t.saved_login ? `${t.saved_login.login} · ${t.saved_login.server}${t.recovering ? ' · logging back in…' : ''}` : 'none: log in once below')}
          {row('Algo trading allowed', t.login ? (t.trade_allowed ? 'Yes' : 'No: orders will be refused') : '—',
               t.login ? (t.trade_allowed ? 'var(--green)' : 'var(--red)') : undefined)}
          {t.message && !t.connected && <p style={{ ...muted, fontSize: 12.5, margin: '8px 0 0' }}>{t.message}</p>}
          {t.configured && t.login && !showForm && (
            <button className="btn btn-sm btn-secondary" style={{ marginTop: 10 }} disabled={busyTrading} onClick={() => setOpen(true)}>
              <KeyRound size={14} /> Log in to a different account
            </button>
          )}
        </div>
        {t.configured && showForm && (
          <form onSubmit={submit} autoComplete="off" style={{ display: 'grid', gap: 10, alignContent: 'start' }}>
            <label style={{ display: 'grid', gap: 4 }}><span style={{ ...muted, fontSize: 12.5 }}>Account number</span>
              <input style={{ ...input, width: "100%" }} inputMode="numeric" required value={f.login}
                     onChange={(e) => setF({ ...f, login: e.target.value.replace(/\D/g, '') })} placeholder="e.g. 40123456" /></label>
            <label style={{ display: 'grid', gap: 4 }}><span style={{ ...muted, fontSize: 12.5 }}>MT5 trading password</span>
              <input style={{ ...input, width: "100%" }} type="password" required autoComplete="new-password" value={f.password}
                     onChange={(e) => setF({ ...f, password: e.target.value })} /></label>
            <label style={{ display: 'grid', gap: 4 }}><span style={{ ...muted, fontSize: 12.5 }}>Server (as shown in Deriv's Trader's Hub)</span>
              <input style={{ ...input, width: "100%" }} list="news-servers" required value={f.server}
                     onChange={(e) => setF({ ...f, server: e.target.value })} placeholder="Deriv-Demo" />
              <datalist id="news-servers">{SERVERS.map((x) => <option key={x} value={x} />)}</datalist></label>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
              <button className="btn btn-sm btn-primary" disabled={busy || busyTrading}>
                {busy ? <Loader2 size={14} className="spin" /> : <KeyRound size={14} />} Log in the news terminal
              </button>
              {open && <button type="button" className="btn btn-sm btn-secondary" onClick={() => setOpen(false)}>Cancel</button>}
            </div>
            <span style={{ ...muted, fontSize: 12 }}>The login is kept encrypted on this server, so after a restart AlgoEdge logs the news terminal back in by itself (MT5 keeps the account but asks for the password again). This server's main trading accounts are refused.</span>
          </form>
        )}
        {!t.configured && (
          <pre style={{ fontSize: 12.5, whiteSpace: 'pre-wrap', margin: 0 }}>{`The news terminal is not installed on this server. In the Hostinger terminal:
sudo bash /opt/algoedge/src/deploy/linux/add_terminal.sh demo-news 18821 95 demo   # demo server
sudo bash /opt/algoedge/src/deploy/linux/add_terminal.sh live-news 18822 96 live   # live server`}</pre>
        )}
      </div>
      {msg && <p style={{ margin: '10px 0 0', fontSize: 13, color: msg.ok ? 'var(--green)' : 'var(--red)' }}>{msg.text}</p>}
    </Section>
  );
}

// ── settings ─────────────────────────────────────────────────────────────────
function SettingsTab({ data, rules, setRules, onSaved }) {
  const [msg, setMsg] = useState('');
  const [busy, setBusy] = useState(false);
  const set = (k, v) => setRules((r) => ({ ...r, [k]: v }));
  const setInst = (i, k, v) => setRules((r) => ({ ...r, instruments: r.instruments.map((x, j) => (j === i ? { ...x, [k]: v } : x)) }));
  const kinds = data?.kinds || [];
  const ev = new Set(rules.events || []);
  const toggleKind = (k) => {
    let next = new Set(ev);
    if (k === 'ALL') next = next.has('ALL') ? new Set() : new Set(['ALL']);
    else { next.delete('ALL'); if (next.has(k)) next.delete(k); else next.add(k); }
    set('events', [...next]);
  };
  const save = async () => {
    setBusy(true); setMsg('');
    try { await news.save({ rules }); setMsg('Saved'); onSaved(); } catch (e) { setMsg(e?.response?.data?.detail || e.message); }
    setBusy(false);
  };
  const v = (inst, k) => (inst[k] ?? rules[k]);
  return (
    <>
      <Section title="Which releases" icon={CalendarClock}
               note="Every high-impact USD release comes from ForexFactory's weekly calendar, plus an estimated NFP date for the weeks it does not cover yet and anything you add by hand on the Calendar tab.">
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
          {['ALL', ...kinds.filter((k) => k !== 'CUSTOM')].map((k) => (
            <button key={k} className={`btn btn-sm ${ev.has(k) ? 'btn-primary' : 'btn-secondary'}`} title={KIND_HELP[k]} onClick={() => toggleKind(k)}>{k}</button>
          ))}
        </div>
      </Section>
      <Section title="Timing, size and the other side" icon={Settings2}>
        <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap' }}>
          <Field label="Grid goes in (seconds before)" hint="10 to 900 s before the release"><Num value={rules.lead_seconds} onChange={(x) => set('lead_seconds', x)} step={10} /></Field>
          <Field label="Remove unfilled after (min)"><Num value={rules.cancel_unfilled_after_min} onChange={(x) => set('cancel_unfilled_after_min', x)} /></Field>
          <Field label="Flat after (min)"><Num value={rules.flat_after_min} onChange={(x) => set('flat_after_min', x)} /></Field>
          <Field label="Sizing" hint="fixed: each instrument's base lot as set; risk: the largest base lot whose worst case fits the share of the account">
            <select value={rules.sizing} style={input} onChange={(e) => set('sizing', e.target.value)}>
              <option value="fixed">Fixed base lot</option><option value="risk">From the account balance</option>
            </select>
          </Field>
          {rules.sizing === 'risk' && <Field label="Account share at risk (%)" hint="what the worst case of all instruments together may cost. 10-25% is the range that survived the backtests; 100% blew both news accounts on CPI, 10 Dec"><Num value={rules.risk_pct} onChange={(x) => set('risk_pct', x)} /></Field>}
          {rules.sizing === 'risk' && <Field label="Gap allowance (× initial stop)" hint="sizing assumes a stop can fill this many initial stops beyond itself. CPI 10 Dec: $2.40 stops filled $10-13 away (≈ 4-5×). With 'keep both sides' the worst case is counted for both sides"><Num value={rules.gap_slippage_x} onChange={(x) => set('gap_slippage_x', x)} step={0.5} /></Field>}
          <Field label="The other side" hint="keep: both sides stay until the unfilled ones are removed; cancel_first: the first fill removes the other side">
            <select value={rules.opposite} style={input} onChange={(e) => set('opposite', e.target.value)}>
              <option value="keep">Keep both sides</option><option value="cancel_first">First fill removes the other side</option>
            </select>
          </Field>
          {rules.opposite === 'cancel_first' && (
            <Field label="After a reversal" hint="once the first side is stopped out AT A LOSS, lay ONE fresh grid the other way (never after a profitable exit or a hand close)">
              <select value={rules.rearm_after_reversal ? '1' : '0'} style={input} onChange={(e) => set('rearm_after_reversal', e.target.value === '1')}>
                <option value="0">Nothing more</option><option value="1">One fresh grid the other way</option>
              </select>
            </Field>
          )}
          <Field label="End of the release" hint="follow the spike only: the first position closed in profit by its trailing stop ends the release - the rest is closed, every order removed, no retracement followed">
            <select value={rules.end_on_trail_exit === false ? '0' : '1'} style={input} onChange={(e) => set('end_on_trail_exit', e.target.value === '1')}>
              <option value="1">On the spike's trailing exit</option><option value="0">At flat time (old)</option>
            </select>
          </Field>
          <Field label="Loss limit per release (%)" hint="close everything once the news account's equity is this far below its balance at the start of the release (0 = off)">
            <Num value={rules.max_loss_pct} onChange={(x) => set('max_loss_pct', x)} />
          </Field>
          <Field label="Skip a release within (min)" hint="a release this soon after one already traded is not traded, e.g. the Fed press conference 30 min after the statement (0 = off)">
            <Num value={rules.cluster_minutes} onChange={(x) => set('cluster_minutes', x)} step={15} />
          </Field>
          <Field label="Skip titles containing" hint="comma separated; releases whose title contains any of these are not traded">
            <WordList value={rules.skip_titles} onChange={(x) => set('skip_titles', x)} />
          </Field>
          <Field label="Dry run" hint="log what would be done on the live prices, send nothing">
            <select value={rules.dry_run ? '1' : '0'} style={input} onChange={(e) => set('dry_run', e.target.value === '1')}>
              <option value="1">Yes: send nothing</option><option value="0">No: trade the news account</option>
            </select>
          </Field>
        </div>
      </Section>
      <Section title="Instruments" icon={Newspaper}
               note="Each release is traded on every enabled instrument at once. Distances are in the instrument's own price: dollars on gold, index points on US Tech 100, price on EURUSD. Every order carries its initial stop the moment it fills; the stop then trails the price."
               right={<button className="btn btn-sm btn-secondary" onClick={() => set('instruments', [...(rules.instruments || []), { symbol: '', enabled: true }])}><Plus size={14} /> Add instrument</button>}>
        <div style={{ overflowX: 'auto' }}>
          <table style={{ borderCollapse: 'collapse', fontSize: 12.5, minWidth: 1100 }}>
            <thead>
              <tr style={muted}>
                {['On', 'Symbol', 'Levels/side', 'Step', 'First offset', 'Ladder', 'Base lot', 'Initial stop', 'Trail', 'Trail from', 'Trail step', 'Max spread', 'Lots per side', ''].map((h) => (
                  <th key={h} style={{ textAlign: 'left', padding: '4px 6px', fontWeight: 500 }}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {(rules.instruments || []).map((inst, i) => {
                const mult = multiples(v(inst, 'levels'), v(inst, 'ladder'), v(inst, 'custom_lots'));
                const lots = mult.reduce((a, m) => a + m * Number(v(inst, 'base_lot') || 0), 0);
                return (
                  <tr key={i}>
                    <td style={{ padding: 4 }}><input type="checkbox" checked={inst.enabled !== false} onChange={(e) => setInst(i, 'enabled', e.target.checked)} /></td>
                    <td style={{ padding: 4 }}><input value={inst.symbol} style={{ ...input, width: 120 }} onChange={(e) => setInst(i, 'symbol', e.target.value)} /></td>
                    <td style={{ padding: 4 }}><Num value={v(inst, 'levels')} onChange={(x) => setInst(i, 'levels', x)} step={1} width={70} /></td>
                    {['step', 'first_offset'].map((k) => <td key={k} style={{ padding: 4 }}><Num value={v(inst, k)} onChange={(x) => setInst(i, k, x)} width={85} /></td>)}
                    <td style={{ padding: 4 }}>
                      <select value={v(inst, 'ladder')} style={input} onChange={(e) => setInst(i, 'ladder', e.target.value)}>
                        <option value="double_pairs">1,1,2,2,4,4…</option><option value="double">1,2,4,8…</option>
                        <option value="linear">1,2,3,4…</option><option value="flat">all equal</option>
                      </select>
                    </td>
                    {['base_lot', 'initial_sl', 'trail_distance', 'trail_start', 'trail_step', 'max_spread'].map((k) => (
                      <td key={k} style={{ padding: 4 }}><Num value={v(inst, k)} onChange={(x) => setInst(i, k, x)} width={80} /></td>
                    ))}
                    <td style={{ padding: 4, whiteSpace: 'nowrap' }} title={mult.map((m) => (m * Number(v(inst, 'base_lot') || 0)).toFixed(2)).join(', ')}>{lots.toFixed(2)}</td>
                    <td style={{ padding: 4 }}><button className="btn btn-sm btn-secondary" onClick={() => set('instruments', rules.instruments.filter((_, j) => j !== i))}><Trash2 size={13} /></button></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <p style={{ ...muted, fontSize: 12.5, marginTop: 8 }}>
          Blank cells use the general values. Lots per side = every order on one side added up; with the 1,1,2,2… ladder the last
          orders are the biggest, so a clean one-way release builds the largest position in its direction.
        </p>
      </Section>
      <div style={{ display: 'flex', gap: 10, alignItems: 'center', marginBottom: 20 }}>
        <button className="btn btn-primary" disabled={busy} onClick={save}><Save size={14} /> Save settings</button>
        {msg && <span style={{ fontSize: 13, color: msg === 'Saved' ? 'var(--green)' : 'var(--red)' }}>{msg}</span>}
      </div>
    </>
  );
}

// ── calendar ─────────────────────────────────────────────────────────────────
function CalendarTab() {
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: qk('news', 'calendar'), queryFn: () => news.calendar().then((r) => r.data.events), refetchInterval: 300000 });
  const [form, setForm] = useState({ title: '', time: '', kind: 'CUSTOM' });
  const [msg, setMsg] = useState('');
  const add = async () => {
    setMsg('');
    try {
      await news.addEvent({ ...form, time: new Date(form.time).toISOString() });
      setForm({ title: '', time: '', kind: 'CUSTOM' });
      qc.invalidateQueries({ queryKey: qk('news') });
    } catch (e) { setMsg(e?.response?.data?.detail || e.message); }
  };
  return (
    <Section title="Upcoming releases" icon={CalendarClock}
             note="Times in your browser's time zone. Selected = news trading acts on it with the current settings.">
      <Table head={['When', 'Kind', 'Release', 'Source', 'Traded', '']}
             rows={(data || []).map((e) => [when(e.time), e.kind, e.title, e.source,
               { v: e.selected ? 'yes' : 'no', c: e.selected ? 'var(--green)' : undefined },
               e.source === 'manual' && e.id ? <button className="btn btn-sm btn-secondary" onClick={() => news.removeEvent(e.id).then(() => qc.invalidateQueries({ queryKey: qk('news') }))}><Trash2 size={13} /></button> : ''])} />
      <div style={{ display: 'flex', gap: 10, alignItems: 'flex-end', flexWrap: 'wrap', marginTop: 12 }}>
        <Field label="Name"><input value={form.title} style={{ ...input, width: 220 }} onChange={(e) => setForm({ ...form, title: e.target.value })} placeholder="e.g. Powell speech" /></Field>
        <Field label="Time (your time zone)"><input type="datetime-local" value={form.time} style={input} onChange={(e) => setForm({ ...form, time: e.target.value })} /></Field>
        <Field label="Kind">
          <select value={form.kind} style={input} onChange={(e) => setForm({ ...form, kind: e.target.value })}>
            {Object.keys(KIND_HELP).filter((k) => k !== 'ALL').map((k) => <option key={k} value={k}>{k}</option>)}
          </select>
        </Field>
        <button className="btn btn-sm btn-primary" disabled={!form.title || !form.time} onClick={add}><Plus size={14} /> Add release</button>
        {msg && <span style={{ color: 'var(--red)', fontSize: 13 }}>{msg}</span>}
      </div>
    </Section>
  );
}

// ── backtest ─────────────────────────────────────────────────────────────────
function BacktestResult({ rep, onUse }) {
  const [inst, setInst] = useState(0);
  const p = rep.per_instrument?.[inst];
  const rows = useMemo(() => (p?.rows || []).filter((r) => r.pnl != null).reduce((out, r) => {
    const prev = out.length ? out[out.length - 1].cum : 0;
    out.push({ name: `${r.kind} ${r.time.slice(0, 10)}`, pnl: r.pnl, cum: +(prev + r.pnl).toFixed(2) });
    return out;
  }, []), [p]);
  const s = rep.summary || {};
  return (
    <>
      <div className="metrics-grid" style={{ marginBottom: 12 }}>
        <Kpi label="Net" value={signed(s.net)} color={tone(s.net)} sub={`${pct(s.return_pct)} on ${money(rep.balance, 0)}`} />
        <Kpi label="Releases in profit" value={`${s.in_profit ?? 0} / ${s.events ?? 0}`} sub={`win rate ${s.win_rate ?? '—'}%`} />
        <Kpi label="Profit factor" value={s.profit_factor ?? '—'} sub={`avg win ${money(s.avg_win)} · avg loss ${money(s.avg_loss)}`} />
        <Kpi label="Max drawdown" value={money(s.max_drawdown)} color="var(--red)" sub={`${s.max_drawdown_pct ?? '—'}% of the balance`} />
        <Kpi label="Worst open loss" value={money(s.worst_open_loss)} color="var(--red)" sub={`${s.worst_open_loss_pct ?? '—'}% · max ${s.max_lots} lots open`} />
      </div>
      {rep.account && (
        <div style={{ ...muted, fontSize: 13, marginBottom: 12, lineHeight: 1.5 }}>
          <b style={{ color: 'var(--text-primary)' }}>On one running balance</b> (all instruments together, each release sized from the balance at that moment):{' '}
          {money(rep.balance, 0)} → <span style={{ color: tone(rep.account.net) }}>{money(rep.account.end)}</span> ({pct(rep.account.return_pct)}),
          max drawdown {money(rep.account.max_dd)} ({rep.account.max_dd_pct}%), worst release {money(rep.account.worst_day)}
          {rep.account.blown && <b style={{ color: 'var(--red)' }}> · the account was wiped out on {rep.account.blown_at?.slice(0, 10)}</b>}
        </div>
      )}
      {(rep.per_instrument || []).length > 1 && (
        <div style={{ display: 'flex', gap: 6, marginBottom: 10 }}>
          {rep.per_instrument.map((x, i) => <button key={x.symbol} className={`btn btn-sm ${i === inst ? 'btn-primary' : 'btn-secondary'}`} onClick={() => setInst(i)}>{x.symbol}</button>)}
        </div>
      )}
      {p && (
        <>
          <div style={{ ...muted, fontSize: 13, marginBottom: 6 }}>{p.symbol}: base lot {p.base_lot} · net {signed(p.summary.net)} · {p.summary.in_profit}/{p.summary.events} releases in profit</div>
          <div style={{ height: 260 }}>
            <ResponsiveContainer>
              <ComposedChart data={rows}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" />
                <XAxis dataKey="name" tick={{ fontSize: 10 }} interval="preserveStartEnd" />
                <YAxis yAxisId="a" tick={{ fontSize: 11 }} />
                <YAxis yAxisId="b" orientation="right" tick={{ fontSize: 11 }} />
                <Tooltip formatter={(x) => money(x)} contentStyle={{ background: 'var(--bg-secondary)', border: '1px solid var(--border)' }} />
                <ReferenceLine yAxisId="a" y={0} stroke="var(--text-secondary)" />
                <Bar yAxisId="a" dataKey="pnl" name="release">{rows.map((r, i) => <Cell key={i} fill={r.pnl >= 0 ? '#3fb68b' : '#f85149'} />)}</Bar>
                <Line yAxisId="b" dataKey="cum" name="running total" stroke="#58a6ff" dot={false} strokeWidth={2} />
              </ComposedChart>
            </ResponsiveContainer>
          </div>
          <h4 style={{ margin: '14px 0 6px' }}>By kind of release</h4>
          <Table head={['Kind', 'Releases', 'In profit', 'Net', 'PF', 'Best', 'Worst', 'Worst open loss']}
                 rows={Object.entries(p.by_kind || {}).map(([k, v]) => [k, v.events, `${v.in_profit}`, { v: signed(v.net), c: tone(v.net) }, v.profit_factor ?? '—', signed(v.best), { v: signed(v.worst), c: tone(v.worst) }, money(v.worst_open_loss)])} />
          <h4 style={{ margin: '14px 0 6px' }}>Release by release</h4>
          <Table head={['Release', 'Result', 'Buys', 'Sells', 'Max lots', 'Worst open', 'Rise', 'Fall', 'Spread max']}
                 rows={(p.rows || []).map((r) => [`${r.kind} ${when(r.time)}`, r.pnl == null ? 'no ticks' : { v: signed(r.pnl), c: tone(r.pnl) }, r.fills_buy ?? '', r.fills_sell ?? '',
                   r.max_lots ?? '', r.worst_float != null ? money(r.worst_float) : '', r.move_up ?? '', r.move_down ?? '', r.spread_release_max ?? ''])} />
        </>
      )}
      {rep.variations?.length > 0 && (
        <>
          <h4 style={{ margin: '16px 0 6px' }}>Variations, best first (net against drawdown and worst open loss)</h4>
          <Table head={['Instrument', 'Levels', 'Ladder', 'Trail', 'Other side', 'Net', 'Return', 'In profit', 'PF', 'Max DD', 'Worst open', '']}
                 rows={rep.variations.slice(0, 25).map((x) => [x.symbol, x.levels, x.ladder, +Number(x.trail_distance).toPrecision(4), x.opposite,
                   { v: signed(x.net), c: tone(x.net) }, pct(x.return_pct), `${x.in_profit}/${x.events}`, x.profit_factor ?? '—', money(x.max_drawdown), money(x.worst_open_loss),
                   <button className="btn btn-sm btn-secondary" onClick={() => onUse(x)}>Use</button>])} />
        </>
      )}
    </>
  );
}

function BacktestTab({ rules, setRules }) {
  const qc = useQueryClient();
  const [kinds, setKinds] = useState(['NFP', 'CPI', 'PPI', 'FOMC']);
  const [balance, setBalance] = useState(500);
  const [sweep, setSweep] = useState(false);
  const [job, setJob] = useState(null);
  const [shown, setShown] = useState(null);
  const [err, setErr] = useState('');
  const jq = useQuery({
    queryKey: qk('news', 'job', job), queryFn: () => news.backtestJob(job).then((r) => r.data), enabled: !!job,
    refetchInterval: (q) => (q.state.data?.status === 'running' || !q.state.data ? 1500 : false),
  });
  const running = !!job && (!jq.data || jq.data.status === 'running');
  const list = useQuery({ queryKey: qk('news', 'backtests', jq.data?.result_id), queryFn: () => news.backtests().then((r) => r.data.backtests) });
  // the finished run shows until another saved one is picked
  const showId = shown || (jq.data?.status === 'done' ? jq.data.result_id : null);
  const rep = useQuery({ queryKey: qk('news', 'bt', showId), queryFn: () => news.backtestGet(showId).then((r) => r.data), enabled: !!showId });
  const start = async () => {
    setErr('');
    try { setShown(null); setJob((await news.backtest({ kinds, balance, sweep, rules })).data.job_id); } catch (e) { setErr(e?.response?.data?.detail || e.message); }
  };
  const use = (x) => {
    setRules((r) => ({ ...r, opposite: x.opposite, instruments: r.instruments.map((i) => (i.symbol === x.symbol
      ? { ...i, levels: x.levels, ladder: x.ladder, trail_distance: +Number(x.trail_distance).toPrecision(4), initial_sl: +Number(x.trail_distance).toPrecision(4) } : i)) }));
    window.alert('Copied into Settings (not saved yet): check the Settings tab and press Save.');
  };
  return (
    <>
      <Section title="Backtest on the broker's ticks" icon={FlaskConical}
               note="Every past release of the chosen kinds, replayed tick by tick with the settings on the Settings tab (saved or not), on this server's own MT5 tick history. Spreads are the broker's real ones, including the release spike; stop orders fill at the tick that reaches them plus slippage.">
        <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', alignItems: 'flex-end' }}>
          <Field label="Releases">
            <div style={{ display: 'flex', gap: 6 }}>
              {['NFP', 'CPI', 'PPI', 'FOMC'].map((k) => (
                <button key={k} className={`btn btn-sm ${kinds.includes(k) ? 'btn-primary' : 'btn-secondary'}`}
                        onClick={() => setKinds(kinds.includes(k) ? kinds.filter((x) => x !== k) : [...kinds, k])}>{k}</button>
              ))}
            </div>
          </Field>
          <Field label="Account balance ($)"><Num value={balance} onChange={setBalance} /></Field>
          <Field label="Variations" hint="also run 36 variations per instrument (levels, ladder, trail, other side) and rank them">
            <select value={sweep ? '1' : '0'} style={input} onChange={(e) => setSweep(e.target.value === '1')}>
              <option value="0">Settings only</option><option value="1">Settings + 36 variations</option>
            </select>
          </Field>
          <button className="btn btn-primary" disabled={running || !kinds.length} onClick={start}>
            {running ? <Loader2 size={14} className="spin" /> : <Play size={14} />} {running ? `${jq.data?.stage || 'Starting'} ${jq.data?.pct ?? 0}%` : 'Run backtest'}
          </button>
          {(err || jq.data?.error) && <span style={{ color: 'var(--red)', fontSize: 13 }}>{err || jq.data.error}</span>}
        </div>
      </Section>
      {rep.data && <Section title="Result" icon={FlaskConical}><BacktestResult rep={rep.data} onUse={use} /></Section>}
      <Section title="Saved backtests">
        <Table head={['When', 'Releases', 'Instruments', 'Net', 'Return', 'Variations', '']}
               rows={(list.data || []).map((b) => [<a href="#" onClick={(e) => { e.preventDefault(); setShown(b.id); }}>{when(b.created_at)}</a>,
                 (b.kinds || []).join(', '), (b.instruments || []).join(', '), { v: signed(b.net), c: tone(b.net) }, pct(b.return_pct), b.sweep ? 'yes' : '',
                 <button className="btn btn-sm btn-secondary" onClick={() => news.backtestRemove(b.id).then(() => qc.invalidateQueries({ queryKey: qk('news', 'backtests') }))}><Trash2 size={13} /></button>])} />
      </Section>
    </>
  );
}

// ── journal ──────────────────────────────────────────────────────────────────
function JournalTab() {
  const { data } = useQuery({ queryKey: qk('news', 'journal'), queryFn: () => news.journal(200).then((r) => r.data.runs), refetchInterval: 30000 });
  const [open, setOpen] = useState(null);
  const one = useQuery({ queryKey: qk('news', 'run', open), queryFn: () => news.run(open).then((r) => r.data), enabled: !!open });
  const runs = data || [];
  const live = runs.filter((r) => r.mode === 'live' && r.pnl != null);
  const net = live.reduce((a, r) => a + r.pnl, 0);
  return (
    <>
      <div className="metrics-grid" style={{ marginBottom: 12 }}>
        <Kpi label="Live releases traded" value={live.length} />
        <Kpi label="Live result" value={signed(net)} color={tone(net)} />
        <Kpi label="In profit" value={`${live.filter((r) => r.pnl > 0).length} / ${live.length}`} />
        <Kpi label="Dry runs" value={runs.filter((r) => r.mode === 'dry').length} />
      </div>
      <Section title="Every release" icon={BookOpen} note="Click a row for its timeline and orders.">
        <Table head={['Release', 'Kind', 'Instrument', 'Mode', 'Status', 'Base lot', 'Buys', 'Sells', 'Max lots', 'Worst open', 'Result', 'Rise', 'Fall', 'Spread max']}
               onRow={(i) => setOpen(runs[i].id)}
               rows={runs.map((r) => [when(r.release_time), r.kind, r.symbol, r.mode, r.status, r.base_lot ?? '—', r.fills_buy, r.fills_sell, r.max_lots,
                 money(r.worst_float), { v: signed(r.pnl), c: tone(r.pnl) }, r.move_up ?? '—', r.move_down ?? '—', r.spread_release_max ?? '—'])} />
      </Section>
      {one.data && (
        <Section title={`${one.data.kind} · ${one.data.symbol} · ${when(one.data.release_time)}`} icon={BookOpen}
                 note={`${one.data.account || ''} · balance ${money(one.data.balance_before)} → ${money(one.data.balance_after)} · ${one.data.sl_moves} stop moves${one.data.note ? ` · ${one.data.note}` : ''}`}>
          <div style={{ display: 'grid', gridTemplateColumns: 'minmax(300px, 1fr) minmax(300px, 1fr)', gap: 12 }}>
            <div style={{ maxHeight: 360, overflow: 'auto', fontFamily: 'var(--font-mono, monospace)', fontSize: 12 }}>
              {(one.data.log || []).map((l, i) => <div key={i}><span style={muted}>{l.t?.slice(11)}</span> {l.what}</div>)}
            </div>
            <Table maxHeight={360} head={['Side', 'Price', 'Lot', 'Ticket']}
                   rows={(one.data.orders || []).map((o) => [o.side === 'B' ? 'buy stop' : 'sell stop', o.price, o.lot, o.ticket ?? (o.error || 'dry')])} />
          </div>
        </Section>
      )}
    </>
  );
}

export default function NewsTrading() {
  const qc = useQueryClient();
  const [tab, setTab] = useState('settings');
  const st = useQuery({
    queryKey: qk('news', 'status'), queryFn: () => news.status().then((r) => r.data),
    refetchInterval: (q) => ((q.state.data?.engine?.active || []).length ? 2000 : 15000),
  });
  const cfg = useQuery({ queryKey: qk('news', 'settings'), queryFn: () => news.settings().then((r) => r.data) });
  // edits on top of the saved settings; null = nothing edited yet
  const [edited, setEdited] = useState(null);
  const rules = edited ?? cfg.data?.rules ?? null;
  const setRules = (fn) => setEdited((prev) => (typeof fn === 'function' ? fn(prev ?? cfg.data.rules) : fn));
  const [saving, setSaving] = useState(false);
  const toggle = async () => {
    const on = !st.data?.enabled;
    if (on && rules && !rules.dry_run && !window.confirm('Turn LIVE news trading on? Orders will be placed on the news account before every selected release.')) return;
    setSaving(true);
    try { await news.save({ enabled: on, rules: cfg.data?.rules }); } catch (e) { window.alert(e?.response?.data?.detail || e.message); }
    setSaving(false);
    qc.invalidateQueries({ queryKey: qk('news') });
  };
  const tabs = [['settings', 'Settings', Settings2], ['calendar', 'Calendar', CalendarClock], ['backtest', 'Backtest', FlaskConical], ['journal', 'Journal', BookOpen]];
  return (
    <>
      <div className="page-header">
        <h2><Newspaper size={22} style={{ display: 'inline', marginRight: 8 }} />News Trading</h2>
        <p>A buy-stop / sell-stop grid around high-impact USD releases, with fast trailing stops, on its own MT5 account.</p>
      </div>
      <StatusPanel st={st.data} onToggle={toggle} saving={saving} />
      <AccountPositions />
      <div style={{ display: 'flex', gap: 8, marginBottom: 14 }}>
        {tabs.map(([k, l, Icon]) => (
          <button key={k} className={`btn btn-sm ${tab === k ? 'btn-primary' : 'btn-secondary'}`} onClick={() => setTab(k)}><Icon size={14} /> {l}</button>
        ))}
      </div>
      {!rules ? <div className="page-loader"><Loader2 className="spin" size={24} /></div> : (
        <>
          {tab === 'settings' && <SettingsTab data={cfg.data} rules={rules} setRules={setRules} onSaved={() => qc.invalidateQueries({ queryKey: qk('news') })} />}
          {tab === 'calendar' && <CalendarTab />}
          {tab === 'backtest' && <BacktestTab rules={rules} setRules={setRules} />}
          {tab === 'journal' && <JournalTab />}
        </>
      )}
    </>
  );
}
