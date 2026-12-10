/**
 * The Portfolio Report in money: every trade sized as the broker would (lot steps, minimum lot, maximum lot, each
 * copy leg on its own), on one balance, under three views - live (compounding at the settings), fixed (the settings'
 * dollars of the STARTING balance) and scaled (the settings x a factor). Monthly and weekly summaries, per-source
 * breakdowns, streaks, best and worst cases (Monte Carlo) and copy fills. Re-price changes any source's risk %, the
 * scale or the minimum-lot rule without re-running a backtest.
 *
 * Server: backend/backtester/portfolio_money.py (money section of a report), POST /api/portfolio-report/{id}/reprice.
 */
import React, { useMemo, useState } from 'react';
import {
  ResponsiveContainer, LineChart, Line, XAxis, YAxis, Tooltip, CartesianGrid, AreaChart, Area, BarChart, Bar, Cell,
  ReferenceLine, ComposedChart, Legend,
} from 'recharts';
import { Loader2, RefreshCw, Save } from 'lucide-react';
import { portfolioReport } from '../services/api';

const G = '#3fb68b'; const R = '#f85149'; const B = '#58a6ff'; const A = '#d29922';
const muted = { color: 'var(--text-secondary, #8b949e)' };
const money = (v, d = 0) => {
  if (v == null || Number.isNaN(v)) return '—';
  const a = Math.abs(v); const s = v < 0 ? '−' : '';
  if (a >= 1e9) return `${s}$${(a / 1e9).toFixed(1)}B`;
  if (a >= 1e6) return `${s}$${(a / 1e6).toFixed(2)}M`;
  return `${s}$${a.toLocaleString('en-US', { maximumFractionDigits: d, minimumFractionDigits: d })}`;
};
const sm = (v, d = 0) => (v == null ? '—' : `${v > 0 ? '+' : ''}${money(v, d)}`);
const pct = (v, d = 1) => (v == null ? '—' : `${v > 0 ? '+' : ''}${Number(v).toFixed(d)}%`);
const tone = (v) => (v == null ? undefined : v > 0 ? G : v < 0 ? R : undefined);
const short = (s) => String(s || '').replace('COPY | ', '').replace(/ 🏆/g, '').replace('AV_GoldenEngulfFlip_v1', 'Golden Engulf Flip')
  .replace('QL_GoldMacro_v1', 'Gold Macro').replace('QL_DipBuy_v1', 'Dip-Buy').replace('VWAP_v1', 'VWAP').replace(' | ', ' · ');
const mname = (m) => new Date(`${m}-01T00:00:00Z`).toLocaleString('en-GB', { month: 'short', year: '2-digit', timeZone: 'UTC' });
const VIEW = {
  live: 'Live: the settings\' risk % of the current balance (compounding)',
  fixed: 'Fixed: the settings\' risk % of the STARTING balance on every trade',
  scaled: 'Scaled: the live view with every risk % × the scale',
};
const tip = { background: 'var(--bg-secondary, #161b22)', border: '1px solid var(--border, #30363d)', fontSize: 12 };

function Section({ title, note, children, right }) {
  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 12, flexWrap: 'wrap' }}>
        <h3 className="card-title" style={{ margin: 0 }}>{title}</h3>{right}
      </div>
      {note && <p style={{ ...muted, fontSize: 13.5, lineHeight: 1.5, margin: '6px 0 12px', maxWidth: 1050 }}>{note}</p>}
      {children}
    </div>
  );
}

function Kpis({ items }) {
  return (
    <div style={{ display: 'grid', gridTemplateColumns: `repeat(auto-fill, minmax(${items.length > 5 ? 140 : 170}px, 1fr))`, gap: 8, marginBottom: 10 }}>
      {items.map(([k, v, c, sub]) => (
        <div key={k} className="metric-card" style={{ padding: 10 }}>
          <div className="metric-label" style={{ fontSize: 11 }}>{k}</div>
          <div className="metric-value" style={{ fontSize: 19, color: c }}>{v}</div>
          {sub && <div style={{ ...muted, fontSize: 11, marginTop: 2 }}>{sub}</div>}
        </div>
      ))}
    </div>
  );
}

function T({ head, rows, maxHeight = 420, small }) {
  const th = { padding: '6px 9px', textAlign: 'right', whiteSpace: 'nowrap', ...muted, fontWeight: 500, borderBottom: '1px solid var(--border, #30363d)', position: 'sticky', top: 0, background: 'var(--bg-secondary, #161b22)' };
  const td = { padding: small ? '3px 8px' : '5px 9px', textAlign: 'right', whiteSpace: 'nowrap', borderBottom: '1px solid var(--border, #21262d)', fontVariantNumeric: 'tabular-nums' };
  return (
    <div style={{ overflow: 'auto', maxHeight, border: '1px solid var(--border, #30363d)', borderRadius: 8 }}>
      <table style={{ borderCollapse: 'collapse', width: '100%', fontSize: small ? 12 : 13 }}>
        <thead><tr>{head.map((h, i) => <th key={i} style={i === 0 ? { ...th, textAlign: 'left' } : th}>{h}</th>)}</tr></thead>
        <tbody>{rows.map((r, i) => (
          <tr key={i}>{r.map((c, j) => {
            const cell = c && typeof c === 'object' && !React.isValidElement(c) ? c : { v: c };
            return <td key={j} style={{ ...td, ...(j === 0 ? { textAlign: 'left' } : {}), color: cell.c }}>{cell.v}</td>;
          })}</tr>
        ))}</tbody>
      </table>
    </div>
  );
}

function EquityDd({ weekly, title, log }) {
  const data = (weekly || []).map(([d, e, dd]) => ({ d, e, dd: -dd }));
  return (
    <>
      <div style={{ ...muted, fontSize: 13, margin: '4px 0' }}>{title}</div>
      <div style={{ height: 230 }}>
        <ResponsiveContainer>
          <AreaChart data={data}>
            <CartesianGrid strokeDasharray="3 3" stroke="#30363d" />
            <XAxis dataKey="d" tick={{ fontSize: 10 }} minTickGap={40} />
            <YAxis scale={log ? 'log' : 'auto'} domain={['auto', 'auto']} tick={{ fontSize: 11 }} tickFormatter={(v) => money(v)} width={70} />
            <Tooltip contentStyle={tip} formatter={(v) => money(v)} />
            <Area dataKey="e" stroke={B} fill={B} fillOpacity={0.12} strokeWidth={2} name="balance" />
          </AreaChart>
        </ResponsiveContainer>
      </div>
      <div style={{ height: 110 }}>
        <ResponsiveContainer>
          <AreaChart data={data}>
            <XAxis dataKey="d" hide />
            <YAxis tick={{ fontSize: 11 }} tickFormatter={(v) => `${v}%`} width={70} />
            <Tooltip contentStyle={tip} formatter={(v) => `${v}%`} />
            <Area dataKey="dd" stroke={R} fill={R} fillOpacity={0.3} name="drawdown" />
          </AreaChart>
        </ResponsiveContainer>
      </div>
    </>
  );
}

function Bars({ data, height = 200, fmt = (v) => v, label }) {
  return (
    <div style={{ height }}>
      <ResponsiveContainer>
        <BarChart data={data}>
          <CartesianGrid strokeDasharray="3 3" stroke="#30363d" vertical={false} />
          <XAxis dataKey="k" tick={{ fontSize: 10 }} minTickGap={8} />
          <YAxis tick={{ fontSize: 11 }} tickFormatter={fmt} width={60} />
          <Tooltip contentStyle={tip} formatter={(v) => fmt(v)} />
          <ReferenceLine y={0} stroke="#8b949e" />
          <Bar dataKey="v" name={label}>{data.map((x, i) => <Cell key={i} fill={x.v >= 0 ? G : R} />)}</Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

const isoWeek = (d) => {
  const t = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()));
  const day = t.getUTCDay() || 7;
  t.setUTCDate(t.getUTCDate() + 4 - day);
  const y0 = new Date(Date.UTC(t.getUTCFullYear(), 0, 1));
  return `${t.getUTCFullYear()}-W${String(Math.ceil(((t - y0) / 86400000 + 1) / 7)).padStart(2, '0')}`;
};
const mondayOf = (key) => {                       // "2026-W05" -> that week's Monday (UTC)
  const [y, w] = key.split('-W').map(Number);
  const jan4 = new Date(Date.UTC(y, 0, 4));
  const mon = new Date(jan4); mon.setUTCDate(jan4.getUTCDate() - ((jan4.getUTCDay() || 7) - 1) + (w - 1) * 7);
  return mon;
};

function WeekGrid({ weeks }) {
  const ks = Object.keys(weeks || {}).sort();
  if (!ks.length) return null;
  const cells = [];
  const end = mondayOf(ks[ks.length - 1]);
  for (let d = mondayOf(ks[0]); d <= end && cells.length < 120; d = new Date(d.getTime() + 7 * 86400000)) {
    const k = isoWeek(d);
    cells.push([k, weeks[k]]);
  }
  return (
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(62px, 1fr))', gap: 3 }}>
      {cells.map(([k, v]) => (
        <div key={k} style={{ background: 'var(--bg-tertiary, #21262d)', borderRadius: 4, padding: '3px 4px', textAlign: 'center' }}>
          <div style={{ ...muted, fontSize: 9.5 }}>{k.slice(5)}</div>
          <div style={{ fontSize: 11, color: v == null ? '#6e7681' : tone(v) }}>{v == null ? '·' : sm(v)}</div>
        </div>
      ))}
    </div>
  );
}

function SourceBlock({ s, p }) {
  const months = Object.entries(p.months || {});
  const weeks = Object.entries(p.weeks || {});
  const cum = weeks.reduce((o, [k, v]) => { o.push({ k: k.slice(5), v, c: (o.length ? o[o.length - 1].c : 0) + v }); return o; }, []);
  const dows = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].filter((d) => p.dow?.[d]);
  return (
    <div className="card" style={{ marginBottom: 12 }}>
      <h4 style={{ margin: '0 0 8px' }}>{short(s)} <span style={{ ...muted, fontSize: 12, fontWeight: 400 }}>{p.kind} · {p.first} → {p.last} · set {p.risk_set}% · really {p.risk_median}% (max {p.risk_max}%)</span></h4>
      <Kpis items={[['Trades', p.n], ['Win rate', `${p.wr}%`], ['Net', sm(p.net), tone(p.net)], ['Profit factor', p.pf ?? '—'], ['Win / loss streak', `${p.ws} / ${p.ls}`],
        ['Avg win / loss', `${money(p.avg_w)} / ${money(p.avg_l)}`]]} />
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(340px, 1fr))', gap: 12 }}>
        <div><div style={{ ...muted, fontSize: 12 }}>Monthly P/L</div><Bars data={months.map(([k, v]) => ({ k: mname(k), v: v[0] }))} height={170} fmt={(v) => money(v)} /></div>
        <div>
          <div style={{ ...muted, fontSize: 12 }}>Weekly P/L and running total</div>
          <div style={{ height: 170 }}>
            <ResponsiveContainer>
              <ComposedChart data={cum}>
                <XAxis dataKey="k" tick={{ fontSize: 9 }} minTickGap={12} />
                <YAxis yAxisId="a" tick={{ fontSize: 10 }} tickFormatter={(v) => money(v)} width={55} />
                <YAxis yAxisId="b" orientation="right" tick={{ fontSize: 10 }} tickFormatter={(v) => money(v)} width={55} />
                <Tooltip contentStyle={tip} formatter={(v) => money(v)} />
                <ReferenceLine yAxisId="a" y={0} stroke="#8b949e" />
                <Bar yAxisId="a" dataKey="v" name="week">{cum.map((x, i) => <Cell key={i} fill={x.v >= 0 ? G : R} />)}</Bar>
                <Line yAxisId="b" dataKey="c" name="running total" stroke={B} dot={false} strokeWidth={1.5} />
              </ComposedChart>
            </ResponsiveContainer>
          </div>
        </div>
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: 12, marginTop: 8 }}>
        <T small maxHeight={260} head={['Month', 'P/L', 'Trades', 'Wins']} rows={months.map(([k, v]) => [mname(k), { v: sm(v[0]), c: tone(v[0]) }, v[1], v[2]])} />
        <T small maxHeight={260} head={['Day', 'Won', 'Lost', 'P/L']} rows={dows.map((d) => [d, p.dow[d][0], p.dow[d][1], { v: sm(p.dow[d][2]), c: tone(p.dow[d][2]) }])} />
        <T small maxHeight={260} head={['', '']} rows={[['Best trade', `${sm(p.best?.[1])} · ${p.best?.[0]}`], ['Worst trade', `${sm(p.worst?.[1])} · ${p.worst?.[0]}`],
          ['Best day', `${sm(p.best_day?.[1])} · ${p.best_day?.[0]}`], ['Worst day', `${sm(p.worst_day?.[1])} · ${p.worst_day?.[0]}`],
          ['Best week', `${sm(p.best_week?.[1])} · ${p.best_week?.[0]}`], ['Worst week', `${sm(p.worst_week?.[1])} · ${p.worst_week?.[0]}`]]} />
      </div>
      <div style={{ ...muted, fontSize: 12, margin: '10px 0 4px' }}>Weekly summary</div>
      <WeekGrid weeks={p.weeks} />
    </div>
  );
}

// every source type gets its own colour, everywhere on the page
const KIND_COLOR = { Strategy: '#58a6ff', 'Copy channel': '#bc8cff', News: '#d29922', Scalper: '#3fb68b' };
const KIND_LABEL = { Strategy: 'Strategy', 'Copy channel': 'Copy', News: 'News', Scalper: 'Scalper' };
const kindOf = (s, p) => p?.kind || (String(s).startsWith('COPY') ? 'Copy channel' : String(s).startsWith('NEWS') ? 'News' : String(s).startsWith('SCALPER') ? 'Scalper' : 'Strategy');
function KindTag({ kind }) {
  const c = KIND_COLOR[kind] || '#8b949e';
  return <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 11, padding: '1px 7px', borderRadius: 10, border: `1px solid ${c}`, color: c, whiteSpace: 'nowrap' }}>
    <span style={{ width: 7, height: 7, borderRadius: 4, background: c }} />{KIND_LABEL[kind] || kind}</span>;
}

/**
 * Every source in one place: identify it (colour + type), find it (search, type filter), sort by any column (click
 * again to reverse), choose which ones count (tick boxes, select all / none of what is shown) and change any risk %;
 * Re-price recomputes the whole money view from the same trades without re-running a backtest.
 */
function SourceExplorer({ rep, money: m, onDone, filter, setFilter }) {
  const base = rep.money_inputs?.risk_of || {};
  const all = Object.keys(base).sort();
  const stats = m.sources || {};
  const [excl, setExcl] = useState(() => new Set(m.exclude || []));
  const [over, setOver] = useState(() => ({ ...(m.overrides || {}) }));
  const [scale, setScale] = useState(m.scale ?? 0.1);
  const [floor, setFloor] = useState(m.floor_forced == null ? '' : m.floor_forced ? 'on' : 'off');
  const [sort, setSort] = useState({ k: 'net', dir: -1 });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const kinds = [...new Set(all.map((s) => kindOf(s, stats[s])))];
  const rows = all.map((s) => ({ s, kind: kindOf(s, stats[s]), p: stats[s] || {} }))
    .filter((x) => (!filter.kinds.length || filter.kinds.includes(x.kind)) && (!filter.q || short(x.s).toLowerCase().includes(filter.q.toLowerCase())));
  const val = (x, k) => (k === 'name' ? short(x.s).toLowerCase() : k === 'kind' ? x.kind : k === 'risk' ? (over[x.s] ?? base[x.s] ?? 0) : (x.p[k] ?? -1e18));
  rows.sort((x, y) => { const a = val(x, sort.k); const b2 = val(y, sort.k); return (a < b2 ? -1 : a > b2 ? 1 : 0) * sort.dir; });
  const head = (k, label) => (
    <span style={{ cursor: 'pointer', userSelect: 'none', textDecoration: sort.k === k ? 'underline' : 'none' }}
          onClick={() => setSort((x) => ({ k, dir: x.k === k ? -x.dir : (k === 'name' || k === 'kind' ? 1 : -1) }))}>
      {label}{sort.k === k ? (sort.dir > 0 ? ' ▲' : ' ▼') : ''}
    </span>
  );
  const setMany = (list, on) => setExcl((x) => { const n = new Set(x); list.forEach((s) => (on ? n.delete(s) : n.add(s))); return n; });
  const go = async (save) => {
    setBusy(true); setErr('');
    try {
      const r = await portfolioReport.reprice(rep.id, { scale: +scale, overrides: Object.fromEntries(Object.entries(over).filter(([, v]) => v !== '' && v != null).map(([k, v]) => [k, +v])),
        exclude: [...excl], floor: floor === '' ? null : floor === 'on' }, save);
      onDone(r.data);
    } catch (e) { setErr(e?.response?.data?.detail || e.message); }
    setBusy(false);
  };
  const inp = { padding: '4px 6px', width: 70, background: 'var(--bg-primary, #0d1117)', color: 'inherit', border: '1px solid var(--border, #30363d)', borderRadius: 5 };
  const included = all.filter((s) => !excl.has(s)).length;
  return (
    <Section title={`Sources · ${included} of ${all.length} counted`}
             note="Click a column name to sort (again to reverse). Tick the sources that should count, change any risk %, then Re-price: every number on the page is recomputed from the same trades - no backtest is re-run. Save keeps it in the report and its PDF.">
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginBottom: 10 }}>
        <input placeholder="Find a source…" value={filter.q} onChange={(e) => setFilter((f) => ({ ...f, q: e.target.value }))} style={{ ...inp, width: 200 }} />
        {kinds.map((k) => {
          const on = filter.kinds.includes(k);
          return <button key={k} className={`btn btn-sm ${on ? 'btn-primary' : 'btn-secondary'}`} style={{ borderColor: KIND_COLOR[k] }}
                         onClick={() => setFilter((f) => ({ ...f, kinds: on ? f.kinds.filter((x) => x !== k) : [...f.kinds, k] }))}>
            <span style={{ display: 'inline-block', width: 8, height: 8, borderRadius: 4, background: KIND_COLOR[k], marginRight: 5 }} />{KIND_LABEL[k] || k} ({all.filter((s) => kindOf(s, stats[s]) === k).length})
          </button>;
        })}
        {filter.kinds.length > 0 && <button className="btn btn-sm btn-secondary" onClick={() => setFilter((f) => ({ ...f, kinds: [] }))}>All types</button>}
        <span style={{ ...muted, fontSize: 12 }}>Shown: </span>
        <button className="btn btn-sm btn-secondary" onClick={() => setMany(rows.map((x) => x.s), true)}>Count all</button>
        <button className="btn btn-sm btn-secondary" onClick={() => setMany(rows.map((x) => x.s), false)}>Count none</button>
      </div>
      <T head={['', head('name', 'Source'), head('kind', 'Type'), head('n', 'Trades'), head('wr', 'Win %'), head('net', 'Net'), head('pf', 'PF'), head('avg_w', 'Avg win'),
        head('avg_l', 'Avg loss'), 'Streaks W/L', head('risk', 'Risk % to use'), 'Real risk']}
         rows={rows.map(({ s, kind, p }) => [
           <input type="checkbox" checked={!excl.has(s)} onChange={() => setMany([s], excl.has(s))} />,
           { v: <span title={s} style={{ opacity: excl.has(s) ? 0.45 : 1 }}>{short(s)}</span> }, { v: <KindTag kind={kind} /> },
           p.n ?? '—', p.wr != null ? `${p.wr}%` : '—', { v: sm(p.net), c: tone(p.net) }, p.pf ?? '—', money(p.avg_w), money(-p.avg_l),
           p.ws != null ? `${p.ws} / ${p.ls}` : '—',
           <input type="number" step="0.1" placeholder={String(base[s] ?? '')} value={over[s] ?? ''} onChange={(e) => setOver((o) => ({ ...o, [s]: e.target.value }))} style={inp} />,
           p.risk_median != null ? `${p.risk_median}% (max ${p.risk_max}%)` : '—'])} />
      <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', alignItems: 'flex-end', marginTop: 10 }}>
        <label style={{ fontSize: 12, ...muted }}>Scaled view: risk ×<br /><input type="number" step="0.05" value={scale} onChange={(e) => setScale(e.target.value)} style={inp} /></label>
        <label style={{ fontSize: 12, ...muted }}>Minimum lot when the size rounds below it<br />
          <select value={floor} onChange={(e) => setFloor(e.target.value)} style={{ ...inp, width: 170 }}>
            <option value="">as each source is set</option><option value="on">always trade the minimum</option><option value="off">skip the trade</option>
          </select>
        </label>
        <button className="btn btn-secondary btn-sm" disabled={busy} onClick={() => go(false)}>{busy ? <Loader2 size={13} className="spin" /> : <RefreshCw size={13} />} Re-price</button>
        <button className="btn btn-primary btn-sm" disabled={busy} onClick={() => go(true)}><Save size={13} /> Re-price and save</button>
        {err && <span style={{ color: R, fontSize: 12 }}>{err}</span>}
      </div>
    </Section>
  );
}

const BOOK = { strategies: 'Strategies only', copy: 'Copy trading only', news: 'News trading only', scalper: 'Scalping bot only', news_scalper: 'News + scalper (news account)' };

export default function PortfolioMoney({ rep }) {
  // the parent keys this component by report id, so a new report starts from its own saved money section
  const [m, setM] = useState(rep.money);
  const [log, setLog] = useState(true);
  const [filter, setFilter] = useState({ q: '', kinds: [] });
  const views = m?.views || {};
  const paths = m?.paths || {};
  const viewsChart = useMemo(() => {
    const by = {};
    ['live', 'fixed', 'scaled'].forEach((k) => (m?.paths?.[k]?.weekly || []).forEach(([d, e]) => { (by[d] = by[d] || { d })[k] = e; }));
    return Object.values(by).sort((a, b) => (a.d < b.d ? -1 : 1));
  }, [m]);
  if (!m) {
    return <Section title="Money view" note="This report was made before broker-accurate sizing existed. Run it again for the money view, monthly and weekly summaries per source, streaks and best / worst cases." />;
  }
  const al = m.all || {};
  const mc = m.monte_carlo || {};
  const fx = paths.fixed || {};
  const months = Object.entries(fx.months || {});
  const weeks = Object.entries(fx.weeks || {});
  const srcs = Object.entries(m.sources || {}).sort((a, b) => b[1].net - a[1].net)
    .filter(([s, p]) => (!filter.kinds.length || filter.kinds.includes(kindOf(s, p))) && (!filter.q || short(s).toLowerCase().includes(filter.q.toLowerCase())));
  const third = Math.ceil(weeks.length / 3);
  const chans = rep.meta?.channels || [];
  return (
    <>
      <Section title="Summary" note={`$${Number(m.balance).toLocaleString()} start · ${rep.start} → ${String(rep.end).slice(0, 10)} · every trade sized with the broker's own lot rules.`}>
        <Kpis items={[['Max drawdown (live)', `−${views.live?.max_dd_pct ?? '—'}%`, R, `${views.live?.dd_from || ''} → ${views.live?.dd_to || ''}`],
          ['Typical drawdown, reshuffled', mc.live ? `−${mc.live.dd_p50}%` : '—', R, mc.live ? `${mc.live.p_dd50}% chance of 50%+` : ''],
          ['Net at fixed risk', sm(al.net), tone(al.net), `${pct(views.fixed?.return_pct, 0)} on the start`], ['Trades', al.n], ['Win rate', `${al.wr ?? '—'}%`], ['Profit factor', al.pf ?? '—']]} />
      </Section>
      <SourceExplorer rep={rep} money={m} onDone={setM} filter={filter} setFilter={setFilter} />
      <Section title="Three ways of sizing the same trades" right={<label style={{ fontSize: 12 }}><input type="checkbox" checked={log} onChange={(e) => setLog(e.target.checked)} /> log scale</label>}>
        <T head={['View', 'End balance', 'Return', 'Max drawdown', 'Deepest $ drop', 'When', 'Most risk open']}
           rows={['live', 'fixed', 'scaled'].map((k) => [k === 'scaled' ? `${VIEW[k]} (×${m.scale})` : VIEW[k], money(views[k]?.end), { v: pct(views[k]?.return_pct, 0), c: tone(views[k]?.return_pct) },
             `−${views[k]?.max_dd_pct}%`, money(-views[k]?.max_dd_usd), `${views[k]?.dd_from || 'start'} → ${views[k]?.dd_to || ''}`, `${views[k]?.max_open_risk_pct}%`])} />
        <div style={{ height: 280, marginTop: 10 }}>
          <ResponsiveContainer>
            <LineChart data={viewsChart}>
              <CartesianGrid strokeDasharray="3 3" stroke="#30363d" />
              <XAxis dataKey="d" tick={{ fontSize: 10 }} minTickGap={40} />
              <YAxis scale={log ? 'log' : 'auto'} domain={['auto', 'auto']} tickFormatter={(v) => money(v)} tick={{ fontSize: 11 }} width={70} />
              <Tooltip contentStyle={tip} formatter={(v) => money(v)} />
              <Legend />
              <ReferenceLine y={m.balance} stroke="#8b949e" strokeDasharray="4 4" />
              <Line dataKey="live" stroke={A} dot={false} strokeWidth={2} name="live" />
              <Line dataKey="fixed" stroke={B} dot={false} strokeWidth={2} name="fixed" />
              <Line dataKey="scaled" stroke={G} dot={false} strokeWidth={2} name={`scaled ×${m.scale}`} />
            </LineChart>
          </ResponsiveContainer>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(420px, 1fr))', gap: 16, marginTop: 12 }}>
          <div><EquityDd weekly={paths.live?.weekly} title="Live: balance and drawdown (weekly)" log={log} /></div>
          <div><EquityDd weekly={paths.fixed?.weekly} title="Fixed: balance and drawdown (weekly)" log={false} /></div>
        </div>
      </Section>
      <Section title="Monthly summary (fixed risk)">
        <Bars data={months.map(([k, v]) => ({ k: mname(k), v: v[1] }))} fmt={(v) => `${v}%`} />
        <T head={['Month', 'P/L', 'Return on the month', 'Balance at month end']} rows={months.map(([k, v]) => [mname(k), { v: sm(v[0]), c: tone(v[0]) }, { v: pct(v[1]), c: tone(v[1]) }, money(v[2])])} />
      </Section>
      <Section title="Weekly summary (fixed risk)">
        <Bars data={weeks.map(([k, v]) => ({ k: k.slice(5), v: v[1] }))} fmt={(v) => `${v}%`} height={180} />
        <T small head={['Week', 'P/L', 'Return', 'Week', 'P/L', 'Return', 'Week', 'P/L', 'Return']}
           rows={Array.from({ length: third }, (_, i) => [0, 1, 2].flatMap((j) => { const w = weeks[i + j * third]; return w ? [w[0].slice(5), { v: sm(w[1][0]), c: tone(w[1][0]) }, { v: pct(w[1][1]), c: tone(w[1][1]) }] : ['', '', '']; }))} />
      </Section>
      <Section title={`Where the profit came from (fixed risk)${filter.kinds.length || filter.q ? ' · filtered' : ''}`} note="Follows the type filter and search above. Real risk (in the Sources table) = the median share of the balance a trade actually put at risk once lots were rounded to the broker's step and, where needed, raised to the minimum lot.">
        <div style={{ height: Math.max(160, 34 * srcs.length) }}>
          <ResponsiveContainer>
            <BarChart data={srcs.map(([s, p]) => ({ k: short(s), v: p.net }))} layout="vertical" margin={{ left: 40 }}>
              <XAxis type="number" tickFormatter={(v) => money(v)} tick={{ fontSize: 11 }} />
              <YAxis type="category" dataKey="k" tick={{ fontSize: 11 }} width={170} />
              <Tooltip contentStyle={tip} formatter={(v) => money(v)} />
              <ReferenceLine x={0} stroke="#8b949e" />
              <Bar dataKey="v">{srcs.map(([s2, p], i) => <Cell key={i} fill={KIND_COLOR[kindOf(s2, p)] || (p.net >= 0 ? G : R)} fillOpacity={p.net >= 0 ? 1 : 0.55} />)}</Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
        {Object.keys(m.books || {}).length > 1 && (
          <>
            <h4 style={{ margin: '14px 0 6px' }}>Each kind of bot alone</h4>
            <T head={['Book', 'Trades', 'Fixed: end', 'Fixed: max DD', 'Live: max DD', 'Live: when', `Scaled ×${m.scale}: end`, 'Scaled: max DD']}
               rows={Object.entries(m.books).map(([k, b]) => [BOOK[k] || k, b.trades, money(b.fixed?.end), `−${b.fixed?.max_dd_pct}%`, `−${b.live?.max_dd_pct}%`,
                 `${b.live?.dd_from || ''} → ${b.live?.dd_to || ''}`, money(b.scaled?.end), `−${b.scaled?.max_dd_pct}%`])} />
          </>
        )}
      </Section>
      <Section title="Best case, worst case: the same trades in a different order" note="3,000 simulated periods, each drawing the same number of trades at random from the real ones (repeats allowed), compounded at the risk each trade really carried.">
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(380px, 1fr))', gap: 16 }}>
          {[['live', 'At the live risk'], ['scaled', `At ×${m.scale} of it`]].map(([k, t]) => mc[k] && (
            <div key={k}>
              <h4 style={{ margin: '0 0 6px' }}>{t}</h4>
              <T head={['', 'Worst 5%', 'Typical', 'Best 5%']} rows={[['Ending balance', money(mc[k].final_p5), money(mc[k].final_p50), money(mc[k].final_p95)],
                ['Max drawdown', `−${mc[k].dd_p95}%`, `−${mc[k].dd_p50}%`, `−${mc[k].dd_p5}%`], ['Chance of a 50%+ drawdown', `${mc[k].p_dd50}%`, '', ''],
                ['Chance of ending below the start', `${mc[k].p_loss}%`, '', '']]} />
            </div>
          ))}
        </div>
      </Section>
      <Section title="Streaks and extremes (whole account, fixed risk)">
        <T head={['', '', '', '']} rows={[['Longest winning streak', `${al.ws} trades`, 'Longest losing streak', `${al.ls} trades`],
          ['Best trade', `${sm(al.best?.[1])} (${al.best?.[0]})`, 'Worst trade', `${sm(al.worst?.[1])} (${al.worst?.[0]})`],
          ['Best day', `${sm(al.best_day?.[1])} (${al.best_day?.[0]})`, 'Worst day', `${sm(al.worst_day?.[1])} (${al.worst_day?.[0]})`],
          ['Best week', `${sm(al.best_week?.[1])} (${al.best_week?.[0]})`, 'Worst week', `${sm(al.worst_week?.[1])} (${al.worst_week?.[0]})`]]} />
        <h4 style={{ margin: '12px 0 6px' }}>By day of the week</h4>
        <T head={['Day', 'Won', 'Lost', 'Win %', 'P/L']} rows={['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].filter((d) => al.dow?.[d]).map((d) => {
          const x = al.dow[d]; return [d, x[0], x[1], `${(100 * x[0] / Math.max(1, x[0] + x[1])).toFixed(1)}%`, { v: sm(x[2]), c: tone(x[2]) }];
        })} />
      </Section>
      <Section title={`Each source on its own (fixed risk) · ${srcs.length}`} note="Follows the type filter and search above; click a source to open it.">
        {srcs.map(([s, p]) => (
          <details key={s} style={{ marginBottom: 6 }}>
            <summary style={{ cursor: 'pointer', display: 'flex', gap: 10, alignItems: 'center', padding: '4px 0' }}>
              <KindTag kind={kindOf(s, p)} /> <b>{short(s)}</b>
              <span style={{ ...muted, fontSize: 12 }}>{p.n} trades · {p.wr}% won · </span><span style={{ color: tone(p.net), fontSize: 12 }}>{sm(p.net)}</span>
            </summary>
            <SourceBlock s={s} p={p} />
          </details>
        ))}
      </Section>
      {chans.length > 0 && (
        <Section title="Copy trading: what actually got filled" note="A signal counts only when the price really reached its entry after the message arrived; targets and stops are checked against the bars in the order the price moved.">
          <T head={['Channel', 'Signals', 'Filled', 'Never filled', 'Price mismatch', 'Skipped', 'Fill rate', 'Legs', 'Min lot rule']}
             rows={chans.map((c) => {
               const st = c.status || {}; const f = st.FILLED || 0;
               const sk = Object.entries(st).filter(([k]) => k.startsWith('SKIP')).reduce((a, [, v]) => a + v, 0);
               return [short(c.title), c.signals, f, st.NO_FILL || 0, st.PRICE_MISMATCH || 0, sk, c.signals ? `${(100 * f / c.signals).toFixed(0)}%` : '—',
                 c.max_legs ? `${c.max_legs} (${(c.split_weights || []).join('/')})` : '—', c.min_lot_floor ? 'trade the minimum' : 'skip'];
             })} />
        </Section>
      )}
    </>
  );
}
